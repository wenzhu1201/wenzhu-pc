"""语音识别：头显只负责把麦克风 PCM 传上来，认字这件事有三个后端可选。

  · backend = "whisper"  —— faster-whisper 本地跑（默认，CPU/显卡都行，最稳）
  · backend = "qwen"     —— 千问 Qwen3-ASR（本机显卡，热起来一句 0.8s 左右）
  · backend = "cloud"    —— 云端 OpenAI 兼容的 /audio/transcriptions（电脑弱也能用）

千问那边不塞进大脑进程（runtime 里没有 torch），而是用一个专门的 venv 起一个
常驻子进程 brain/qwen_asr_worker.py，通过 stdin/stdout 传 PCM。换后端就是杀进程。

whisper 默认走 hf-mirror 镜像下模型（可用 HF_ENDPOINT 覆盖）。
"""
from __future__ import annotations

import base64
import io
import json
import os
import pathlib
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.request
import wave

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

import numpy as np

from cfg import CFG

HERE = pathlib.Path(__file__).resolve().parent
WORKER = HERE / "qwen_asr_worker.py"
QWEN_MODELS = {
    "0.6B": r"D:\soft\AI_soft\text_robot\Qwen3-ASR-Comfy\Qwen3-ASR-Comfy\ComfyUI\models\Qwen3-ASR\Qwen3-ASR-0.6B",
    "1.7B": r"D:\soft\AI_soft\text_robot\Qwen3-ASR-Comfy\Qwen3-ASR-Comfy\ComfyUI\models\Qwen3-ASR\Qwen3-ASR-1.7B",
}
DEFAULT_QWEN_PY = r"D:\soft\AI_soft\text_robot\wenzhu-asr\env\Scripts\python.exe"

# 云端识别：全都走 OpenAI 兼容的 POST {base_url}/audio/transcriptions
CLOUD_PRESETS = [
    {"id": "openai", "name": "OpenAI Whisper（whisper-1）",
     "base_url": "https://api.openai.com/v1", "model": "whisper-1"},
    {"id": "groq", "name": "Groq（whisper-large-v3-turbo，快且便宜）",
     "base_url": "https://api.groq.com/openai/v1", "model": "whisper-large-v3-turbo"},
    {"id": "siliconflow", "name": "硅基流动 SiliconFlow（SenseVoice）",
     "base_url": "https://api.siliconflow.cn/v1", "model": "FunAudioLLM/SenseVoiceSmall"},
    {"id": "custom", "name": "自定义 OpenAI 兼容（自己填地址和模型名）",
     "base_url": "", "model": ""},
]

_lock = threading.Lock()
_model = None
_model_key = None


# ------------------------- 自定义：模型和解释器 ------------------------- #
def whisper_ref(c: dict | None = None) -> str:
    """whisper 用的模型：型号名（small/medium…，没有就自动下）或本地 CTranslate2 文件夹。"""
    c = c or CFG["asr"]
    raw = str(c.get("model") or "small").strip() or "small"
    p = pathlib.Path(raw)
    if p.is_dir():                                  # 用户指了自己文件夹里的模型
        return str(p)
    return raw


def qwen_dir(c: dict | None = None) -> pathlib.Path:
    """千问权重目录：可以是预置名（0.6B/1.7B），也可以是用户自己的绝对路径。"""
    c = c or CFG["asr"]
    raw = str(c.get("qwen_model") or "0.6B").strip() or "0.6B"
    p = pathlib.Path(raw)
    if p.is_dir():                                  # 用户自己挑的权重文件夹
        return p
    return pathlib.Path(QWEN_MODELS.get(raw, QWEN_MODELS["0.6B"]))


def qwen_py(c: dict | None = None) -> pathlib.Path:
    """千问跑在哪个 python 里（得有 torch + transformers>=4.58 + qwen-asr）。"""
    c = c or CFG["asr"]
    return pathlib.Path(str(c.get("qwen_python") or DEFAULT_QWEN_PY).strip() or DEFAULT_QWEN_PY)


def _looks_like_path(s: str) -> bool:
    return (":" in s) or ("\\" in s) or ("/" in s)


def probe_path(raw: str) -> dict:
    """看用户指的东西到底是什么：whisper 模型夹 / 千问权重夹 / python 解释器。"""
    raw = (raw or "").strip().strip('"')
    if not raw:
        return {"ok": False, "kind": "", "detail": "还没填路径"}
    p = pathlib.Path(raw)
    if p.is_file():
        if p.name.lower() in ("python.exe", "python", "pythonw.exe"):
            return {"ok": True, "kind": "python", "path": str(p),
                    "detail": "python 解释器，能用来跑千问 ASR"}
        if p.suffix.lower() == ".bin":
            return {"ok": True, "kind": "whisper", "path": str(p.parent),
                    "detail": "faster-whisper 模型文件，用它所在的文件夹"}
        return {"ok": False, "kind": "", "detail": "这是个文件，不是文件夹"}
    if not p.is_dir():
        return {"ok": False, "kind": "", "detail": "这个路径不存在"}
    names = {x.name.lower() for x in p.iterdir()}
    if "model.bin" in names:
        size = ""
        cfg_file = p / "config.json"
        if cfg_file.is_file():
            try:
                size = str(json.loads(cfg_file.read_text(encoding="utf-8")).get("model_size") or "")
            except Exception:
                pass
        return {"ok": True, "kind": "whisper", "path": str(p),
                "detail": "faster-whisper 模型夹" + (f"（{size}）" if size else "")}
    if "config.json" in names:
        arch = ""
        try:
            cfg_obj = json.loads((p / "config.json").read_text(encoding="utf-8"))
            arch = " ".join(str(x) for x in (cfg_obj.get("architectures") or []) + [str(cfg_obj.get("model_type") or "")])
        except Exception:
            pass
        if "safetensors" not in " ".join(names):
            return {"ok": False, "kind": "", "detail": "有 config.json 但没有模型权重文件（*.safetensors）"}
        if "qwen3" in arch.lower() or "asr" in arch.lower():
            return {"ok": True, "kind": "qwen", "path": str(p),
                    "detail": f"千问 Qwen3-ASR 权重夹（{arch.strip() or 'qwen3_asr'}）"}
        return {"ok": True, "kind": "qwen", "path": str(p),
                "detail": f"看着像 ASR 权重夹（{arch.strip() or '未知架构'}），不是千问的话会加载失败"}
    return {"ok": False, "kind": "", "detail": "这个文件夹里既没有 model.bin，也没有 config.json+权重"}


# ------------------------------ whisper ------------------------------ #
def _resolve_device(c: dict) -> tuple[str, str]:
    """whisper 用什么跑：默认 auto —— 有能用的显卡就显卡，没有就 CPU。

    显卡跑 small 热起来一句 0.18 秒（5090 实测），比 CPU 的 1.2 秒快得多；
    但有的机器没装 CUDA / cuDNN，那边自动落到 CPU int8，一样能用。
    """
    dev = (c.get("device") or "auto").lower()
    ctype = (c.get("compute_type") or "auto").lower()
    if dev == "auto":
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                return "cuda", ("float16" if ctype in ("auto", "") else ctype)
        except Exception as exc:
            print(f"[asr] 探测显卡失败，改用 CPU：{exc}")
        return "cpu", ("int8" if ctype in ("auto", "") else ctype)
    return dev, ("int8" if ctype in ("auto", "") else ctype)


def _get_model():
    global _model, _model_key
    c = CFG["asr"]
    device, ctype = _resolve_device(c)
    ref = whisper_ref(c)
    key = (ref, device, ctype)
    with _lock:
        if _model is not None and _model_key == key:
            return _model
        from faster_whisper import WhisperModel          # 延迟导入，装不上也不影响纯文字模式
        print(f"[asr] 加载 faster-whisper {ref} ({device}/{ctype}) ...")
        try:
            _model = WhisperModel(ref, device=device, compute_type=ctype)
        except Exception as exc:                        # 显卡环境不全时退回 CPU，别把整条链路卡死
            if device == "cpu":
                raise
            print(f"[asr] 显卡跑不起来（{exc}），退回 CPU int8")
            device, ctype = "cpu", "int8"
            _model = WhisperModel(ref, device=device, compute_type=ctype)
        _model_key = (ref, device, ctype)
        print(f"[asr] 就绪（{device}/{ctype}）")
        return _model


def _whisper(pcm: bytes, sample_rate: int) -> str:
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    model = _get_model()
    segments, _info = model.transcribe(
        audio,
        language=CFG["asr"].get("language") or "zh",
        # 不加这句，whisper 中文经常吐繁体
        # 把唤醒词写进提示里，两字人名（文竹）的误识率会明显下降
        initial_prompt="以下是一段普通话口语对话，请用简体中文转写。里面可能出现唤醒词「文竹」。",
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        beam_size=1,
        condition_on_previous_text=False,
    )
    text = "".join(s.text for s in segments).strip()
    # whisper 在纯静音/噪声上容易输出这些套话，直接丢掉
    if text in ("。", ".", "谢谢观看", "字幕由Amara.org社区提供", "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"):
        return ""
    return text


# ------------------------------- 千问 -------------------------------- #
class _QwenWorker:
    """常驻的 Qwen3-ASR 子进程。进程活着就一直复用，死了下次自动重起。"""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.q: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.key: tuple | None = None
        self.ready = False
        self.load_s = None
        self.last_error = ""
        self.err_fh = None

    # -- 生命周期 --
    def _spawn(self, py: str, model: str, device: str, dtype: str, lang: str) -> None:
        self.stop()
        log = HERE / "log" / "qwen_asr.err.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        self.err_fh = open(log, "a", encoding="utf-8", errors="replace")
        self.err_fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 起 {model} ({device}/{dtype})\n")
        self.err_fh.flush()
        flags = 0x08000000 if os.name == "nt" else 0     # CREATE_NO_WINDOW
        self.proc = subprocess.Popen(
            [py, str(WORKER), "--model", model, "--device", device, "--dtype", dtype, "--lang", lang],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err_fh,
            cwd=str(HERE), creationflags=flags,
        )
        self.q = queue.Queue()
        threading.Thread(target=self._reader, args=(self.proc, self.q), daemon=True).start()
        self.ready = False
        self.last_error = ""
        print(f"[asr] 起千问 ASR 子进程：{os.path.basename(model)} ({device}/{dtype})")

    def _reader(self, proc: subprocess.Popen, q: queue.Queue) -> None:
        try:
            for raw in proc.stdout:                       # type: ignore[union-attr]
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("@@"):
                    try:
                        q.put(json.loads(line[2:]))
                    except Exception:
                        continue
        except Exception:
            pass

    def stop(self) -> None:
        p, self.proc = self.proc, None
        self.ready = False
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                p.terminate()
            except Exception:
                pass
        if self.err_fh is not None:
            try:
                self.err_fh.close()
            except Exception:
                pass
            self.err_fh = None

    def ensure(self) -> None:
        c = CFG["asr"]
        py = str(qwen_py(c))
        mdir = str(qwen_dir(c))
        device = c.get("qwen_device") or "cuda:0"
        dtype = c.get("qwen_dtype") or "bfloat16"
        lang = "Chinese"
        key = (py, mdir, device, dtype)
        if self.proc is not None and self.proc.poll() is None:
            if self.key == key:
                return
            self.stop()
        if not pathlib.Path(py).is_file():
            raise RuntimeError(f"千问 ASR 的环境不存在：{py}")
        if not pathlib.Path(mdir).is_dir():
            raise RuntimeError(f"千问 ASR 权重目录不存在：{mdir}")
        self.key = key
        self._spawn(py, mdir, device, dtype, lang)
        msg = self.q.get(timeout=300)                     # 首次加载含热身，给足 5 分钟
        if not msg.get("ok"):
            self.last_error = msg.get("error") or "加载失败"
            self.stop()
            raise RuntimeError(self.last_error)
        self.ready = True
        self.load_s = msg.get("load_s")
        print(f"[asr] 千问 ASR 就绪（{msg.get('model')}，加载+热身 {self.load_s}s）")

    def transcribe(self, pcm: bytes, sr: int) -> str:
        with self.lock:
            self.ensure()
            req = {"pcm_b64": base64.b64encode(pcm).decode(), "sr": sr}
            assert self.proc is not None and self.proc.stdin is not None
            self.proc.stdin.write((json.dumps(req) + "\n").encode())
            self.proc.stdin.flush()
            msg = self.q.get(timeout=180)
            if not msg.get("ok"):
                raise RuntimeError(msg.get("error") or "识别失败")
            return (msg.get("text") or "").strip()


_qwen = _QwenWorker()


def _qwen_transcribe(pcm: bytes, sample_rate: int) -> str:
    return _qwen.transcribe(pcm, sample_rate)


# ------------------------------- 云端 -------------------------------- #
def cloud_cfg(c: dict | None = None) -> dict:
    c = c or CFG["asr"]
    return {"base_url": str(c.get("cloud_base") or "").strip().rstrip("/"),
            "model": str(c.get("cloud_model") or "").strip(),
            "api_key": str(c.get("cloud_key") or "").strip(),
            "language": str(c.get("language") or "zh").strip()}


def key_hint(key: str) -> str:
    if not key:
        return "未填写"
    return f"{key[:4]}…{key[-4:]}" if len(key) > 10 else "已填写"


def _wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate or 16000))
        w.writeframes(pcm)
    return buf.getvalue()


def _cloud_transcribe(pcm: bytes, sample_rate: int) -> str:
    c = cloud_cfg()
    if not c["base_url"] or not c["model"]:
        raise RuntimeError("云端识别没填接口地址或模型名")
    if not c["api_key"]:
        raise RuntimeError("云端识别没填 API Key")
    boundary = "----wenzhu" + str(int(time.time() * 1000))
    parts: list[bytes] = []

    def field(name: str, value: str) -> None:
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                      f"{value}\r\n").encode("utf-8"))

    field("model", c["model"])
    if c["language"]:
        field("language", c["language"])
    field("response_format", "json")
    file_head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                 f"filename=\"speech.wav\"\r\nContent-Type: audio/wav\r\n\r\n").encode("utf-8")
    body = b"".join(parts) + file_head + _wav_bytes(pcm, sample_rate) + \
        f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        c["base_url"] + "/audio/transcriptions", data=body, method="POST",
        headers={"Authorization": f"Bearer {c['api_key']}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"云端返回 {exc.code}：{detail}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"云端连不上：{exc}") from exc

    txt = ""
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            txt = str(obj.get("text") or "")
            if not txt and obj.get("choices"):
                txt = str((obj["choices"][0].get("message") or {}).get("content") or "")
    except Exception:
        txt = raw
    return txt.strip()


def probe_cloud(base_url: str, api_key: str) -> dict:
    """用 GET {base}/models 轻探一下地址和 key（404 说明服务商没这个接口，但地址是通的）。"""
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "detail": "还没填接口地址"}
    req = urllib.request.Request(base + "/models", method="GET",
                                 headers={"Authorization": f"Bearer {(api_key or '').strip()}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            n = len(json.loads(r.read().decode("utf-8", "replace")).get("data") or [])
        return {"ok": True, "detail": f"通了，这个 key 能看到 {n} 个模型"}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"ok": True, "detail": "地址通（这家没开放 /models，照样能识别）"}
        if exc.code in (401, 403):
            return {"ok": False, "detail": f"Key 不对或没权限（HTTP {exc.code}）"}
        return {"ok": False, "detail": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"连不上：{exc}"[:160]}


# --------------------------- 扫本机已有模型 --------------------------- #
def _skip_dir(name: str) -> bool:
    low = name.lower()
    return low in {".git", "node_modules", "__pycache__", "venv", ".venv", "env",
                   "site-packages", "dist", "build", "$recycle.bin", "windows",
                   "system32", "appdata"}


def scan_local_models(budget: float = 9.0) -> list[dict]:
    """在常见目录里自动找 whisper(CTranslate2) 和千问/Qwen3-ASR 权重夹。
    有扫描预算，找不到也不会把界面卡死。"""
    home = pathlib.Path.home()
    roots: list[pathlib.Path] = []
    for p in (pathlib.Path("D:/soft"), pathlib.Path("E:/soft"),
              home / ".cache" / "huggingface" / "hub", home / ".cache" / "whisper",
              home / "Documents", pathlib.Path("D:/AI"), pathlib.Path("E:/AI")):
        if p.is_dir():
            roots.append(p)
    for letter in "CDEFGH":
        q = pathlib.Path(f"{letter}:/soft")
        if q.is_dir() and q not in roots:
            roots.append(q)

    found: dict[str, dict] = {}
    t0 = time.time()
    for root in roots:
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            if time.time() - t0 > budget:
                break
            depth = len(pathlib.Path(dirpath).parts) - base_depth
            if depth >= 5:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if not _skip_dir(d)]
            names = {x.lower() for x in filenames}
            if "model.bin" in names:
                p = pathlib.Path(dirpath)
                found[str(p)] = {"kind": "whisper", "path": str(p), "name": p.name}
            elif "config.json" in names and any(n.endswith(".safetensors") for n in names):
                try:
                    cfg_obj = json.loads((pathlib.Path(dirpath) / "config.json").read_text(encoding="utf-8"))
                except Exception:
                    cfg_obj = {}
                arch = " ".join([str(x) for x in (cfg_obj.get("architectures") or [])] +
                                [str(cfg_obj.get("model_type") or "")]).lower()
                if "asr" in arch or "qwen3" in arch:
                    p = pathlib.Path(dirpath)
                    found[str(p)] = {"kind": "qwen", "path": str(p), "name": p.name}
    return list(found.values())[:40]


# ------------------------------ 对外接口 ------------------------------ #
def backend() -> str:
    b = (CFG["asr"].get("backend") or "whisper").lower()
    return b if b in ("whisper", "qwen", "cloud") else "whisper"


def _too_quiet(pcm: bytes) -> bool:
    """整段没声音（RMS 很低）就别送去认了，省得模型瞎编。"""
    if len(pcm) < 320:
        return True
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    return float(np.sqrt((a * a).mean())) < 0.0025


def transcribe(pcm: bytes, sample_rate: int = 16000) -> str:
    """PCM16 单声道 → 文本。识别不出返回空串。"""
    if not pcm or len(pcm) < sample_rate // 8:      # 不足 125ms 当没说话
        return ""
    if _too_quiet(pcm):
        return ""
    if backend() == "cloud":
        return _cloud_transcribe(pcm, sample_rate)
    if backend() == "qwen":
        return _qwen_transcribe(pcm, sample_rate)
    return _whisper(pcm, sample_rate)


def warmup() -> None:
    if backend() == "cloud":        # 云端不用预热，也别去加载本地模型
        return
    try:
        if backend() == "qwen":
            _qwen.ensure()
        else:
            _get_model()
    except Exception as exc:
        print(f"[asr] 预加载失败：{exc}")


def reset() -> None:
    """换后端时调用：把旧的东西放掉，别让两套模型同时占着。"""
    global _model, _model_key
    with _lock:
        _model = None
        _model_key = None
    _qwen.stop()


def status() -> dict:
    c = CFG["asr"]
    if backend() == "cloud":
        cc = cloud_cfg(c)
        return {"backend": "cloud", "model": cc["model"], "base_url": cc["base_url"],
                "key_hint": key_hint(cc["api_key"]), "custom": False,
                "ready": bool(cc["base_url"] and cc["model"] and cc["api_key"]),
                "loading": False, "load_s": 0, "error": ""}
    if backend() == "qwen":
        d = qwen_dir(c)
        preset = str(c.get("qwen_model") or "0.6B") in QWEN_MODELS
        return {"backend": "qwen", "qwen_model": (str(c.get("qwen_model") or "0.6B") if preset else d.name),
                "qwen_dir": str(d), "qwen_python": str(qwen_py(c)), "custom": not preset,
                "ready": bool(_qwen.ready), "loading": bool(_qwen.proc is not None and not _qwen.ready),
                "load_s": _qwen.load_s, "error": _qwen.last_error}
    ref = whisper_ref(c)
    return {"backend": "whisper", "model": ref,
            "device": (_model_key[1] if _model_key else _resolve_device(c)[0]),
            "compute_type": (_model_key[2] if _model_key else _resolve_device(c)[1]),
            "custom": _looks_like_path(ref),
            "ready": _model is not None, "loading": False, "error": ""}
