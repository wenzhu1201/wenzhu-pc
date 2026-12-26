"""配置加载。所有模块共享同一个 CFG 字典。"""
from __future__ import annotations

import json
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent

_DEFAULT = {
    "server": {
        "host": "0.0.0.0",
        "port": 8770,
        "beacon_port": 8771,
        "token": "lan-8770-change-me",
    },
    "llm": {
        "provider": "ollama",          # ollama | openai
        "base_url": "http://127.0.0.1:11434",
        "model": "qwen4:35b-a3b-q4_K_M",
        "api_key": "",
        "temperature": 0.3,
        "num_ctx": 8192,
        "max_steps": 8,
        "timeout": 180,
        "keep_alive": "30m",
        # 除了本机，还想让头显里能选别的机器上的 ollama，就在这里加，例如
        # [{"label": "3080Ti", "base_url": "http://192.168.31.11:11434"}]
        # 不给就只列本机——别人的电脑上装的模型和我们无关，扫的是他自己那台。
        "ollama_hosts": [],
    },
    "asr": {
        "enabled": True,
        "backend": "whisper",         # whisper | qwen（千问 Qwen3-ASR，走本机显卡）
        "model": "small",
        "device": "auto",             # auto | cpu | cuda（whisper 用，auto=有显卡就显卡）
        "compute_type": "auto",       # auto | int8 | float16
        "language": "zh",
        "qwen_python": r"D:\soft\AI_soft\text_robot\wenzhu-asr\env\Scripts\python.exe",
        "qwen_model": "0.6B",         # 0.6B | 1.7B
        "qwen_device": "cuda:0",
        "qwen_dtype": "bfloat16",
    },
    "tts": {
        "enabled": True,
        # 念白只用你自己的声音（GPT-SoVITS + 固定干音），不再提供别的女声
        "provider": "gptsovits",
        "voice": "zh-CN-XiaoxiaoNeural",
        "rate": "+8%",
        "gptsovits": {
            "base_url": "http://127.0.0.1:9880",
            "dir": "",
            "ref_audio_path": "",     # 留空就用随包的 voice/prompt.wav
            "prompt_text": "",
        },
    },
    "agent": {
        "name": "球球",
        "system_prompt": "",
    },
    "wol": {},                        # {pc名: "AA:BB:CC:DD:EE:FF"}
}


def _merge(dst: dict, src: dict) -> dict:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst.setdefault(k, v)
    return dst


def load() -> dict:
    path = pathlib.Path(os.environ.get("LANAGENT_CONFIG", ROOT / "config.json"))
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:                                  # 配置坏了也要能起来
            print(f"[cfg] config.json 读取失败({exc})，使用默认配置")
    merged = _merge(data, json.loads(json.dumps(_DEFAULT)))
    # 念白锁死成用户自己的声音：老 config 里即使写着 edge，也不许再切回系统女声
    merged.setdefault("tts", {})["provider"] = "gptsovits"
    return merged


CFG = load()


def save() -> None:
    path = pathlib.Path(os.environ.get("LANAGENT_CONFIG", ROOT / "config.json"))
    path.write_text(json.dumps(CFG, ensure_ascii=False, indent=2), encoding="utf-8")


def notes_path() -> pathlib.Path:
    return ROOT / "notes.json"


def load_notes() -> list[str]:
    p = notes_path()
    if not p.is_file():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


# 每个用这套东西的人名字都不一样，记名字只会记错——凡是这类"我叫什么"的笔记一律不存
_NAME_NOTE = ("名字", "叫什么", "叫我", "称呼", "alter ego", "name is", "my name")


def _is_name_note(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in _NAME_NOTE)


def add_note(text: str) -> None:
    if _is_name_note(text):
        print(f"[note] 名字类的笔记不记：{text}")
        return
    items = load_notes()
    if text and text not in items:
        items.append(text)
    notes_path().write_text(json.dumps(items[-40:], ensure_ascii=False, indent=2), encoding="utf-8")
