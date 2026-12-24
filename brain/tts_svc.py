"""念白（语音合成）的连接管理 —— 让别人的电脑也能用上「这个声音」。

念白从来不封在 exe 里：exe 和大脑只负责把文字 POST 给 GPT-SoVITS 的 /tts，
真正出声的是用户自己那份 GPT-SoVITS（api_v2.py）。所以这里做三件事：

  1. 固定音源：软件随包带一段干音 voice/prompt.wav（200 多 KB），
     不管用户的 GPT-SoVITS 装在哪、权重是不是自己的，都用这段干音当参考，
     念出来的就是这个声音（零样本）；用户自己有微调权重也能照常指过去。
  2. 自动找服务：先看 9880 通没通，再扫本机几个常见目录找 api_v2.py。
  3. 一键拉起来：用 GPT-SoVITS 目录里的 runtime\\python.exe 起 api_v2.py，
     起完等端口就绪再返回，控制台不需要用户敲命令。
"""
from __future__ import annotations

import os
import pathlib
import socket
import subprocess
import time

from cfg import CFG

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
BUNDLED_PROMPT = ROOT / "voice" / "prompt.wav"
BUNDLED_PROMPT_TEXT = "我把那个文件放到桌面上了，你等会儿看一下。"

# 扫盘只看这些地方，且限定深度，别把用户硬盘翻个底朝天
SCAN_ROOTS = [
    r"D:\soft\AI_soft", r"E:\soft\AI_soft", r"C:\soft\AI_soft",
    r"D:\soft", r"E:\soft", r"D:\AI", r"E:\AI",
    pathlib.Path(os.path.expanduser("~")) / "Desktop",
    pathlib.Path(os.path.expanduser("~")) / "Downloads",
    pathlib.Path(os.path.expanduser("~")) / "Documents",
]
NAME_HINTS = ("gpt-sovits", "gpt_sovits", "gptsovits", "sovits")
PY_CANDIDATES = (
    r"runtime\python.exe",
    r"python.exe",
    r".venv\Scripts\python.exe",
    r"venv\Scripts\python.exe",
    r"runtime\Scripts\python.exe",
)


def port_open(host: str = "127.0.0.1", port: int = 9880, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def c() -> dict:
    return CFG["tts"].get("gptsovits") or {}


def prompt_path() -> pathlib.Path:
    """参考干音：配置里那份能用就用，不能就用随包带的（谁装都是同一个音源）。"""
    raw = str(c().get("ref_audio_path") or "").strip().strip('"')
    if raw:
        p = pathlib.Path(raw)
        if p.is_file() and p.stat().st_size > 4096:
            return p
    return BUNDLED_PROMPT


def prompt_text() -> str:
    p = prompt_path()
    if p == BUNDLED_PROMPT:
        return BUNDLED_PROMPT_TEXT
    return str(c().get("prompt_text") or BUNDLED_PROMPT_TEXT)


def base_url() -> str:
    return (str(c().get("base_url") or "http://127.0.0.1:9880")).rstrip("/")


def hostport(url: str | None = None) -> tuple[str, int]:
    u = (url or base_url()).replace("http://", "").replace("https://", "").rstrip("/")
    if ":" in u:
        h, _, p = u.partition(":")
        try:
            return h or "127.0.0.1", int(p)
        except Exception:
            return h or "127.0.0.1", 9880
    return u or "127.0.0.1", 9880


def running(url: str | None = None) -> bool:
    h, p = hostport(url)
    return port_open(h, p)


def info() -> dict:
    p = prompt_path()
    provider = str(CFG["tts"].get("provider") or "edge").lower()
    return {
        "provider": provider,
        "mode": "gptsovits" if provider == "gptsovits" else "edge",
        "base_url": base_url(),
        "running": running(),
        "dir": str(c().get("dir") or ""),
        "ref_audio": str(p),
        "ref_audio_exists": p.is_file(),
        "prompt_missing": not p.is_file(),
        "ref_is_bundled": p == BUNDLED_PROMPT,
        "ref_audio_mb": round(p.stat().st_size / 1024 / 1024, 2) if p.is_file() else 0.0,
        "prompt_text": prompt_text(),
        "edge_voice": CFG["tts"].get("voice", "zh-CN-XiaoxiaoNeural"),
        "bundled": str(BUNDLED_PROMPT),
    }


def _find_py(dir: pathlib.Path) -> str:
    for rel in PY_CANDIDATES:
        p = dir / rel
        if p.is_file():
            return str(p)
    return ""


def _looks_like_sovits(dir: pathlib.Path) -> bool:
    return (dir / "api_v2.py").is_file()


def scan(budget_s: float = 6.0) -> list[dict]:
    """在常见目录里找 GPT-SoVITS（认 api_v2.py），带时间预算，扫到就停。"""
    t0 = time.time()
    seen: set[str] = set()
    found: list[dict] = []

    def add(p: pathlib.Path) -> bool:
        key = str(p).lower()
        if key in seen:
            return False
        seen.add(key)
        api = p / "api_v2.py"
        py = _find_py(p)
        weights = any((p / d).is_dir() for d in
                      ("GPT_weights_v2Pro", "SoVITS_weights_v2Pro", "GPT_weights_v2", "SoVITS_weights_v2"))
        found.append({"path": str(p), "api": str(api), "python": py,
                      "weights": weights, "name": p.name})
        return True

    saved = str(c().get("dir") or "").strip()
    if saved and pathlib.Path(saved).is_dir():
        add(pathlib.Path(saved))

    for root in SCAN_ROOTS:
        rp = root if isinstance(root, pathlib.Path) else pathlib.Path(root)
        if not rp.is_dir():
            continue
        if _looks_like_sovits(rp):
            add(rp)
        base_depth = len(rp.parts)
        for cur, dirs, _files in os.walk(rp):
            if time.time() - t0 > budget_s:
                return found
            curp = pathlib.Path(cur)
            depth = len(curp.parts) - base_depth
            if depth >= 3:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in
                       ("node_modules", "__pycache__", "site-packages", "windows", "程序文件")]
            for d in list(dirs):
                if _looks_like_sovits(curp / d):
                    add(curp / d)
            if _looks_like_sovits(curp):
                add(curp)
    return found


def detect() -> dict:
    """一次给全：端口通不通 + 本机有哪些 GPT-SoVITS。"""
    t0 = time.time()
    env = {"9880": running()}
    found = scan()
    best = ""
    for item in found:
        if item["python"]:
            best = item["path"]
            break
    if not best and found:
        best = found[0]["path"]
    return {"port_open": env["9880"], "found": found, "suggest": best,
            "ms": int((time.time() - t0) * 1000)}


def probe(url: str | None = None, text: str = "你好，我是文竹。", timeout: float = 90.0) -> dict:
    """让对方的 GPT-SoVITS 念一句短的，确认真能出声（不是只有端口开着）。"""
    import httpx

    base = (url or base_url()).rstrip("/")
    h, p = hostport(base)
    if not port_open(h, p):
        return {"ok": False, "detail": f"{base} 连不上（服务没起来？）", "ms": 0}
    ref = prompt_path()
    if not ref.is_file():
        return {"ok": False, "ms": 0,
                "detail": r"没有参考干音：放一段 10~20 秒干音到 voice\prompt.wav，或在 config.json 填 ref_audio_path"}
    payload = {
        "text": text, "text_lang": c().get("text_lang", "zh"),
        "ref_audio_path": str(prompt_path()), "prompt_text": prompt_text(),
        "prompt_lang": c().get("prompt_lang", "zh"),
        "text_split_method": "cut5", "batch_size": 1, "media_type": "wav",
        "streaming_mode": False, "speed_factor": float(c().get("speed", 1.05)),
    }
    t0 = time.time()
    try:
        with httpx.Client(timeout=timeout) as cli:
            r = cli.post(f"{base}/tts", json=payload)
            ms = int((time.time() - t0) * 1000)
            if r.status_code >= 400:
                return {"ok": False, "detail": f"HTTP {r.status_code}：{r.text[:160]}", "ms": ms}
            n = len(r.content)
            return {"ok": n > 1024, "bytes": n, "ms": ms,
                    "detail": "出声了" if n > 1024 else f"返回太短（{n} 字节）"}
    except Exception as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"[:200],
                "ms": int((time.time() - t0) * 1000)}


def start(dir_path: str, port: int = 9880, wait_s: float = 150.0) -> dict:
    """用对方那份 GPT-SoVITS 自带的 python 把 api_v2.py 拉起来。"""
    d = pathlib.Path(str(dir_path).strip().strip('"'))
    if not d.is_dir():
        return {"ok": False, "detail": f"没有这个文件夹：{d}"}
    api = d / "api_v2.py"
    if not api.is_file():
        return {"ok": False, "detail": f"{d} 里没有 api_v2.py，看着不像 GPT-SoVITS"}
    if running(f"http://127.0.0.1:{port}"):
        return {"ok": True, "already": True, "detail": f"{port} 已经在跑了"}
    py = _find_py(d)
    if not py:
        return {"ok": False, "detail": "没找到它的 python（runtime\\python.exe 之类），先用它自带的启动脚本起一次再回来点"}

    log = d / "api_v2.文竹.log"
    try:
        fh = open(log, "a", encoding="utf-8", errors="replace")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen([py, "-s", "api_v2.py", "-a", "127.0.0.1", "-p", str(port)],
                         cwd=str(d), stdout=fh, stderr=subprocess.STDOUT,
                         creationflags=flags, close_fds=True)
    except Exception as exc:
        return {"ok": False, "detail": f"起不来：{type(exc).__name__}: {exc}"}

    t0 = time.time()
    while time.time() - t0 < wait_s:
        if running(f"http://127.0.0.1:{port}"):
            return {"ok": True, "seconds": int(time.time() - t0), "log": str(log),
                    "detail": "已就绪"}
        time.sleep(2)
    return {"ok": False, "detail": f"等了 {int(wait_s)} 秒还没起来，看日志：{log}", "log": str(log)}


def save(base_url_: str | None = None, dir_path: str | None = None,
         provider: str | None = None, prompt_text_: str | None = None,
         ref_audio: str | None = None) -> dict:
    g = CFG["tts"].setdefault("gptsovits", {})
    if base_url_:
        u = base_url_.strip().rstrip("/")
        if not u.lower().startswith(("http://", "https://")):
            raise ValueError("接口地址要以 http:// 或 https:// 开头")
        g["base_url"] = u
    if dir_path is not None:
        g["dir"] = str(dir_path).strip().strip('"')
    if ref_audio is not None:
        g["ref_audio_path"] = str(ref_audio).strip().strip('"')
    if prompt_text_:
        g["prompt_text"] = prompt_text_.strip()
    if provider:
        pv = provider.strip().lower()
        if pv not in ("gptsovits", "edge"):
            raise ValueError("音色来源只能是 gptsovits / edge")
        CFG["tts"]["provider"] = pv
    return info()
