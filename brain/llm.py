"""大模型接入层：Ollama 原生接口 / 任意 OpenAI 兼容接口（收费 API 或 vLLM、LM Studio）。

内部统一用一套「中立消息」格式：
    {"role":"system"|"user"|"assistant"|"tool", "content": str,
     "tool_calls":[{"id":str,"name":str,"args":dict}], "tool_call_id":str}
对外再按 provider 转成 Ollama / OpenAI 的报文。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import httpx

from cfg import CFG


class LLMError(RuntimeError):
    pass


def _tool_calls_from_ollama(msg: dict) -> list[dict]:
    out = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        out.append({"id": tc.get("id") or uuid.uuid4().hex[:8],
                    "name": fn.get("name", ""),
                    "args": args or {}})
    return out


def _tool_calls_from_openai(msg: dict) -> list[dict]:
    out = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except Exception:
            args = {}
        out.append({"id": tc.get("id") or uuid.uuid4().hex[:8],
                    "name": fn.get("name", ""),
                    "args": args})
    return out


def _to_ollama(msgs: list[dict]) -> list[dict]:
    out = []
    for m in msgs:
        role = m["role"]
        if role == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m.get("content") or "",
                "tool_calls": [{"function": {"name": tc["name"], "arguments": tc["args"]}}
                               for tc in m["tool_calls"]],
            })
        elif role == "tool":
            out.append({"role": "tool", "content": m.get("content") or ""})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def _to_openai(msgs: list[dict]) -> list[dict]:
    out = []
    for m in msgs:
        role = m["role"]
        if role == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m.get("content") or None,
                "tool_calls": [{
                    "id": tc["id"], "type": "function",
                    "function": {"name": tc["name"],
                                 "arguments": json.dumps(tc["args"], ensure_ascii=False)},
                } for tc in m["tool_calls"]],
            })
        elif role == "tool":
            out.append({"role": "tool",
                        "tool_call_id": m.get("tool_call_id") or "",
                        "content": m.get("content") or ""})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


class LLMClient:
    """一次 chat 调用：返回 {"content": str, "tool_calls": [...]}"""

    def __init__(self) -> None:
        self.cfg = CFG["llm"]

    @property
    def model(self) -> str:
        return self.cfg["model"]

    async def chat(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        provider = (self.cfg.get("provider") or "ollama").lower()
        if provider == "ollama":
            return await self._ollama(messages, tools)
        return await self._openai(messages, tools)

    # ---------- Ollama ----------
    async def _ollama(self, messages: list[dict], tools: list[dict] | None) -> dict:
        base = self.cfg["base_url"].rstrip("/")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _to_ollama(messages),
            "stream": False,
            "options": {
                "temperature": self.cfg["temperature"],
                "num_ctx": self.cfg["num_ctx"],
            },
        }
        if tools:
            payload["tools"] = tools
        if self.cfg.get("keep_alive"):
            payload["keep_alive"] = self.cfg["keep_alive"]
        if "think" in self.cfg:
            # 语音场景要秒回，思考型模型（qwen3 等）先吐一堆推理再说话，必须关掉
            payload["think"] = bool(self.cfg["think"])
        try:
            async with httpx.AsyncClient(timeout=self.cfg["timeout"]) as cli:
                r = await cli.post(f"{base}/api/chat", json=payload)
                r.raise_for_status()
                data = r.json()
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"Ollama 返回 {exc.response.status_code}: {exc.response.text[:300]}") from exc
        except Exception as exc:
            raise LLMError(f"连不上 Ollama({base})：{exc}") from exc

        msg = data.get("message") or {}
        return {"content": (msg.get("content") or "").strip(),
                "tool_calls": _tool_calls_from_ollama(msg)}

    # ---------- OpenAI 兼容 ----------
    async def _openai(self, messages: list[dict], tools: list[dict] | None) -> dict:
        base = self.cfg["base_url"].rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _to_openai(messages),
            "temperature": self.cfg["temperature"],
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {"Content-Type": "application/json"}
        if self.cfg.get("api_key"):
            headers["Authorization"] = f"Bearer {self.cfg['api_key']}"
        try:
            async with httpx.AsyncClient(timeout=self.cfg["timeout"]) as cli:
                r = await cli.post(f"{base}/chat/completions", json=payload, headers=headers)
                r.raise_for_status()
                data = r.json()
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"API 返回 {exc.response.status_code}: {exc.response.text[:300]}") from exc
        except Exception as exc:
            raise LLMError(f"连不上 API({base})：{exc}") from exc

        msg = (data.get("choices") or [{}])[0].get("message") or {}
        return {"content": (msg.get("content") or "").strip(),
                "tool_calls": _tool_calls_from_openai(msg)}

    async def warmup(self) -> None:
        """先把模型拉进显存。否则用户说的第一句话要等它从硬盘加载两分钟。"""
        if (self.cfg.get("provider") or "ollama").lower() != "ollama":
            return
        base = self.cfg["base_url"].rstrip("/")
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": "你好"}],
            "stream": False,
            "options": {"num_predict": 1, "num_ctx": self.cfg["num_ctx"]},
        }
        if self.cfg.get("keep_alive"):
            payload["keep_alive"] = self.cfg["keep_alive"]
        if "think" in self.cfg:
            payload["think"] = bool(self.cfg["think"])
        try:
            async with httpx.AsyncClient(timeout=600) as cli:
                r = await cli.post(f"{base}/api/chat", json=payload)
                r.raise_for_status()
            print("[llm] 模型已预热进显存")
        except Exception as exc:
            print(f"[llm] 预热失败（不影响使用）：{exc}")

    async def list_models(self) -> list[str]:
        if (self.cfg.get("provider") or "ollama").lower() != "ollama":
            return []
        base = self.cfg["base_url"].rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=8) as cli:
                r = await cli.get(f"{base}/api/tags")
                r.raise_for_status()
                return [m["name"] for m in r.json().get("models", [])]
        except Exception:
            return []
