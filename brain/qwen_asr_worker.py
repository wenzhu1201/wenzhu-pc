# -*- coding: utf-8 -*-
"""Qwen3-ASR 常驻子进程（用专门的 venv 跑，大脑本体不装 torch）。

为什么单开一个进程：
  · 大脑跑在 lan-agent\\runtime 里，没装 torch/transformers，塞进去太重；
  · 模型只加载一次，热起来之后一句 0.8 秒左右（5090 / bf16）；
  · 换回 whisper 时直接杀掉它，不留显存。

协议（一行一个 JSON）：
  收：{"pcm_b64": "...", "sr": 16000, "language": "Chinese"}
  发：以 "@@ " 开头的行 —— @@ {"ok": true, "text": "…", "ms": 812}
      模型自己会往 stdout 打 "Setting pad_token_id…" 之类的杂音，所以统一加前缀，
      大脑只认 "@@ " 开头的行。

stdin 读到 EOF（大脑退出/被杀）时自己退出，不会留孤儿进程占显存。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time

# 拿到真正的 stdout，然后把 1 号描述符挪去 stderr：
# 之后所有库里的 print 都进 stderr，不会污染协议。
_real = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
os.dup2(2, 1)


def send(obj: dict) -> None:
    _real.write("@@ " + json.dumps(obj, ensure_ascii=False) + "\n")
    _real.flush()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="Qwen3-ASR 权重目录")
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--dtype", default="bfloat16", choices=["bfloat16", "float16", "float32"])
    ap.add_argument("--lang", default="Chinese")
    a = ap.parse_args()

    import numpy as np
    import torch
    from qwen_asr import Qwen3ASRModel

    dtype = {"bfloat16": torch.bfloat16, "float16": torch.float16, "float32": torch.float32}[a.dtype]
    t0 = time.time()
    try:
        model = Qwen3ASRModel.from_pretrained(a.model, dtype=dtype, device_map=a.device)
    except Exception as exc:                                    # 权重不全/显存不够都走这里
        send({"ok": False, "fatal": True, "error": f"{type(exc).__name__}: {exc}"[:400]})
        return
    load_s = round(time.time() - t0, 1)

    # 先空跑一次把 CUDA 图/内核都热上，否则第一句要等十几秒
    try:
        t0 = time.time()
        model.transcribe((np.zeros(16000, dtype="float32"), 16000), language=a.lang)
        load_s = round(time.time() - t0 + load_s, 1)
    except Exception as exc:
        print(f"[qwen-asr] 热身失败（不影响后面用）：{exc}", file=sys.stderr)

    send({"ok": True, "ready": True, "load_s": load_s, "model": os.path.basename(a.model.rstrip("\\/"))})

    for line in sys.stdin:                                       # EOF 就退出
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            pcm = base64.b64decode(req.get("pcm_b64") or "")
            sr = int(req.get("sr") or 16000)
            audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            lang = req.get("language") or a.lang
            t0 = time.time()
            out = model.transcribe((audio, sr), language=lang)
            text = (getattr(out[0], "text", "") if out else "") or ""
            send({"ok": True, "text": text.strip(), "ms": int((time.time() - t0) * 1000)})
        except Exception as exc:                                 # 单句失败不能拖死进程
            send({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})


if __name__ == "__main__":
    main()
