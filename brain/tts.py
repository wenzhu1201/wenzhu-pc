"""语音合成：edge-tts（微软在线，中文自然、免费），失败时退回本地 SAPI。

返回 (bytes, mime) —— mime 是 audio/mpeg 或 audio/wav，头显端直接用 MediaPlayer 放。
"""
from __future__ import annotations

import hashlib
import pathlib
import re
import tempfile

from cfg import CFG

import tts_svc

CACHE = pathlib.Path(__file__).resolve().parent / "tts_cache"
CACHE.mkdir(exist_ok=True)

_STRIP = re.compile(r"[*#`_>|]+")


async def warmup() -> None:
    """先把参考音色的特征算出来缓存住。

    第一次调 GPT-SoVITS 要 40 秒（算参考音频的 hubert 特征 + 编 CUDA kernel），
    之后一句十来字只要 1 秒左右。所以开机就偷偷跑一句，别让用户替你等这 40 秒。
    """
    if (CFG["tts"].get("provider") or "edge").lower() != "gptsovits":
        return
    if not tts_svc.running():          # 服务没起就别干等 60 秒超时
        print("[tts] GPT-SoVITS 9880 没开，这次先用默认声音（控制台「语音合成」页可一键拉起）")
        return
    import time

    t0 = time.time()
    data, _ = await _gptsovits("你好")
    print(f"[tts] 音色已就位（{time.time() - t0:.0f}s）：" +
          ("成功" if data else "没出声，先退回晓晓"))
async def _gptsovits(text: str) -> tuple[bytes, str]:
    """让本机的 GPT-SoVITS（api_v2.py）用她自己的音色念。

    只需要一段 5~15 秒的参考音频 + 那段话的文字，零样本就能克隆，不用训练。
    """
    import httpx

    c = CFG["tts"].get("gptsovits") or {}
    base = (c.get("base_url") or "http://127.0.0.1:9880").rstrip("/")
    if not tts_svc.running(base):
        return b"", ""
    # 参考干音：配置里那份没坏就用配置的，没有就用随包带的（换电脑也是同一个音源）
    payload = {
        "text": text,
        "text_lang": c.get("text_lang", "zh"),
        "ref_audio_path": str(tts_svc.prompt_path()),
        "prompt_text": tts_svc.prompt_text(),
        "prompt_lang": c.get("prompt_lang", "zh"),
        "text_split_method": c.get("text_split_method", "cut5"),
        "batch_size": 1,
        "media_type": "wav",
        "streaming_mode": False,
        "top_k": 15,
        "top_p": 1.0,
        "temperature": 1.0,
        "speed_factor": float(c.get("speed", 1.05)),
    }
    if not payload["ref_audio_path"]:
        print("[tts] 还没配参考音频 ref_audio_path")
        return b"", ""
    try:
        async with httpx.AsyncClient(timeout=float(c.get("timeout", 60))) as cli:
            r = await cli.post(f"{base}/tts", json=payload)
            r.raise_for_status()
            data = r.content
        if len(data) > 1024:
            return data, "audio/wav"
        print(f"[tts] GPT-SoVITS 返回太短：{len(data)} 字节")
    except Exception as exc:
        print(f"[tts] GPT-SoVITS 出错：{type(exc).__name__}: {exc}")
    return b"", ""


def _split_sentences(text: str, min_chars: int = 12, max_parts: int = 3) -> list[str]:
    """按标点切成几段，让 GPT-SoVITS 并行合成——多句回答能省掉一大截等待。"""
    import re as _re
    pieces = [p for p in _re.split(r"(?<=[。！？；!?;])", text) if p.strip()]
    parts: list[str] = []
    buf = ""
    for p in pieces:
        buf += p
        if len(buf) >= min_chars:
            parts.append(buf)
            buf = ""
    if buf:
        if parts:
            parts[-1] += buf
        else:
            parts.append(buf)
    while len(parts) > max_parts:          # 太长就合并尾巴，别把显卡挤爆
        parts[-2] += parts.pop()
    return [p for p in parts if p.strip()]


def _join_wavs(blobs: list[bytes]) -> bytes:
    """把同格式的 wav 拼成一条，省得头显那边排队播。"""
    import io
    import wave

    if len(blobs) == 1:
        return blobs[0]
    out = io.BytesIO()
    writer = None
    for b in blobs:
        try:
            with wave.open(io.BytesIO(b), "rb") as r:
                if writer is None:
                    writer = wave.open(out, "wb")
                    writer.setnchannels(r.getnchannels())
                    writer.setsampwidth(r.getsampwidth())
                    writer.setframerate(r.getframerate())
                writer.writeframes(r.readframes(r.getnframes()))
        except Exception as exc:
            print(f"[tts] 拼接失败（{type(exc).__name__}），就用第一段")
            return blobs[0]
    if writer is None:
        return blobs[0]
    writer.close()
    return out.getvalue()


async def _gptsovits_long(text: str) -> tuple[bytes, str]:
    import asyncio

    parts = _split_sentences(text)
    if len(parts) == 1:
        return await _gptsovits(parts[0])
    got = await asyncio.gather(*(_gptsovits(p) for p in parts), return_exceptions=True)
    blobs = [g[0] for g in got if isinstance(g, tuple) and g[0]]
    if not blobs:
        return b"", ""
    return _join_wavs(blobs), "audio/wav"


def normalize(text: str) -> str:
    """把 markdown 之类的东西去掉，念出来才不别扭。"""
    text = _STRIP.sub("", text or "")
    text = re.sub(r"\s*\n+\s*", "，", text)
    text = re.sub(r"[（(].*?[)）]", "", text)
    return text.strip()[:400]


async def speak(text: str) -> tuple[bytes, str]:
    clean = normalize(text)
    if not clean:
        return b"", ""

    provider = (CFG["tts"].get("provider") or "edge").lower()
    if provider == "gptsovits":
        got = await _gptsovits_long(clean)
        if got[0]:
            return got
        print("[tts] 本地克隆音色没出声音，退回晓晓")

    voice = CFG["tts"].get("voice", "zh-CN-XiaoxiaoNeural")
    rate = CFG["tts"].get("rate", "+0%")
    key = hashlib.sha1(f"{voice}|{rate}|{clean}".encode()).hexdigest()[:16]
    hit = CACHE / f"{key}.mp3"
    if hit.is_file() and hit.stat().st_size > 512:
        return hit.read_bytes(), "audio/mpeg"

    try:
        import edge_tts
        buf = bytearray()
        comm = edge_tts.Communicate(clean, voice, rate=rate)
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                buf.extend(chunk["data"])
        if len(buf) > 512:
            hit.write_bytes(buf)
            return bytes(buf), "audio/mpeg"
    except Exception as exc:
        print(f"[tts] edge-tts 失败：{exc}")

    # 兜底：本地 SAPI（只在 32/64 位 pywin32 可用时）
    try:
        import win32com.client
        sp = win32com.client.Dispatch("SAPI.SpVoice")
        stream = win32com.client.Dispatch("SAPI.SpFileStream")
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fh:
            path = fh.name
        stream.Open(path, 3, False)
        sp.AudioOutputStream = stream
        sp.Speak(clean)
        stream.Close()
        data = pathlib.Path(path).read_bytes()
        pathlib.Path(path).unlink(missing_ok=True)
        return data, "audio/wav"
    except Exception as exc:
        print(f"[tts] 本地 SAPI 也失败：{exc}")
    return b"", ""
