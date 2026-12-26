"""语音合成：只用她自己的声音。

念白锁死在「你自己的声音」这一条路上：文字 POST 给本机 GPT-SoVITS（api_v2.py）的 /tts，
参考干音固定用配置里那份（换谁的电脑都是这个音源）。不再保留任何别的女声兜底 ——
合成不出来就宁可不说话，也好过突然换成标准女声。
"""
from __future__ import annotations

import re

from cfg import CFG

import tts_svc

_STRIP = re.compile(r"[*#`_>|]+")


async def _ensure_service() -> bool:
    """9880 没开就先试着自己拉起来（GPT-SoVITS 的目录是配好的）。"""
    import asyncio

    if tts_svc.running():
        return True
    d = str((CFG["tts"].get("gptsovits") or {}).get("dir") or "").strip()
    if not d:
        return False
    print("[tts] 9880 没开，正在拉起 GPT-SoVITS…")
    r = await asyncio.to_thread(tts_svc.start, d, 9880, 180.0)
    print(f"[tts] 拉起结果：{r.get('detail')}")
    return tts_svc.running()


async def warmup() -> None:
    """开机就把音色焐热：先把服务拉起来、再念一句，别让用户替你等。

    第一次调 GPT-SoVITS 要三四十秒（算参考音频特征 + 编 CUDA kernel），
    之后一句十来字只要一两秒。
    """
    import time

    if not await _ensure_service():
        print("[tts] GPT-SoVITS 没起来，这次念白不会有声音（控制台「语音合成」页可一键拉起）")
        return
    t0 = time.time()
    data, _ = await _gptsovits("你好")
    print(f"[tts] 音色已就位（{time.time() - t0:.0f}s）：" + ("成功" if data else "没出声"))


async def _gptsovits(text: str) -> tuple[bytes, str]:
    """让她自己的 GPT-SoVITS 念。只需要一段十几秒干音 + 那段话的文字，零样本就行。"""
    import httpx

    c = CFG["tts"].get("gptsovits") or {}
    base = (c.get("base_url") or "http://127.0.0.1:9880").rstrip("/")
    if not tts_svc.running(base):
        return b"", ""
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
        print("[tts] 还没配参考干音 ref_audio_path")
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
    pieces = [p for p in re.split(r"(?<=[。！？；!?;])", text) if p.strip()]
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
    got = await _gptsovits_long(clean)
    if got[0]:
        return got
    print("[tts] 你自己的声音没出来：9880 没起 / 参考干音不对 / 服务报错（看上面那行）")
    return b"", ""
