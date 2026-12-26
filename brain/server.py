"""局域网电脑管家 —— 大脑（Brain）

一个进程干四件事：
  1. 当 WebSocket 中枢：等所有 PC 受控端（node）连上来，等头显/网页连上来；
  2. 当大模型网关：在 Ollama（或任何 OpenAI 兼容 API）上跑工具调用循环；
  3. 当耳朵和嘴：faster-whisper / 千问 ASR 把语音转文字，本机 GPT-SoVITS 用她自己的声音念回答；
  4. 当网页控制台：浏览器打开 http://<本机IP>:8770 就能文字下指令、看截屏。

启动：  python server.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import pathlib
import random
import re
import socket
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import httpx

import asr
import tts
import tts_svc
from cfg import CFG, load_notes, save as save_cfg
from llm import LLMClient, LLMError
from tools import TOOLS, Dispatcher, SHOTS

START = time.time()


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        if ip not in ips:
            ips.insert(0, ip)
    except Exception:
        pass
    finally:
        s.close()
    return ips


def broadcast_addrs() -> list[str]:
    out = ["255.255.255.255"]
    for ip in local_ips():
        parts = ip.split(".")
        if len(parts) == 4:
            out.append(".".join(parts[:3] + ["255"]))
    return out


# --------------------------------------------------------------------------- #
# PC 受控端连接池
# --------------------------------------------------------------------------- #
class NodeHub:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.last_shot: dict | None = None
        self.on_change = None
        self.on_push = None

    async def push(self, payload: dict) -> None:
        if self.on_push:
            try:
                await self.on_push(payload)
            except Exception:
                pass

    # --- 查询 ---
    def online_ids(self) -> list[str]:
        return [nid for nid, n in self.nodes.items() if n.get("ws") is not None]

    def resolve(self, name: str) -> str | None:
        name = (name or "").strip().lower()
        if not name:
            return None
        if name in self.nodes:
            return name
        for nid, n in self.nodes.items():
            if n["info"].get("host", "").lower() == name or n["info"].get("alias", "").lower() == name:
                return nid
        for nid, n in self.nodes.items():
            host = n["info"].get("host", "").lower()
            if name in host or host in name:
                return nid
        return None

    def display(self, nid: str) -> str:
        n = self.nodes.get(nid)
        if not n:
            return nid
        return n["info"].get("alias") or n["info"].get("host") or nid

    def describe(self) -> list[dict]:
        out = []
        for nid, n in self.nodes.items():
            i = n["info"]
            out.append({
                "name": self.display(nid),
                "host": i.get("host"), "ip": i.get("ip"), "user": i.get("user"),
                "online": n.get("ws") is not None,
                "screen": i.get("screen"), "windows": i.get("window_titles", [])[:6],
            })
        return out

    # --- 通信 ---
    async def call(self, nid: str, cmd: str, args: dict, timeout: float = 40) -> dict:
        n = self.nodes.get(nid)
        if not n or n.get("ws") is None:
            return {"ok": False, "error": "该电脑不在线"}
        rid = uuid.uuid4().hex[:12]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        n["pending"][rid] = fut
        try:
            await n["ws"].send_text(json.dumps({"type": "cmd", "id": rid,
                                                "name": cmd, "args": args}, ensure_ascii=False))
            res = await asyncio.wait_for(fut, timeout=timeout)
            return res
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"{timeout:.0f} 秒没回应"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            n["pending"].pop(rid, None)

    async def notify_all(self, payload: dict) -> None:
        if self.on_change:
            try:
                await self.on_change(payload)
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# 对话会话
# --------------------------------------------------------------------------- #
class Session:
    def __init__(self, sid: str) -> None:
        self.sid = sid
        self.history: list[dict] = []
        self.awake = False          # 头显端：唤醒词命中后为 True
        self.last = 0.0             # 最近一次有效交互的时间戳
        self.last_partial = 0.0     # 上一遍"文竹"的时间（双词唤醒用：分开说两遍也算）

    MAX_HIST_CHARS = 5000       # 历史按字符预算裁：4B 小模型上下文被撑满会吐空话

    def add(self, role: str, content: str, **extra) -> None:
        m = {"role": role, "content": content}
        m.update(extra)
        self.history.append(m)
        self.history = self.history[-24:]
        while len(self.history) > 1 and \
                sum(len(x.get("content") or "") for x in self.history) > self.MAX_HIST_CHARS:
            self.history.pop(0)
        while self.history and self.history[0]["role"] in ("tool", "assistant") and \
                self.history[0].get("tool_calls") is not None:
            self.history.pop(0)


def system_prompt(hub: NodeHub) -> str:
    a = CFG["agent"]
    pcs = hub.describe()
    if pcs:
        lines = []
        for p in pcs:
            st = "在线" if p["online"] else "离线"
            extra = f"，前台 {p['windows'][0]}" if p.get("windows") else ""
            lines.append(f"- {p['name']}（{p['ip']}，{st}{extra}）")
        pc_txt = "\n".join(lines)
    else:
        pc_txt = "（现在没有任何受控端在线）"

    notes = load_notes()
    note_txt = ("\n用户希望你长期记住的事：\n" + "\n".join(f"- {n}" for n in notes)) if notes else ""

    base = a.get("system_prompt") or ""
    return f"""你是「{a['name']}」，住在用户 PICO 头显里的一个小小的发光圆球，也是这台局域网里所有电脑的总管。
用户不点按钮、不打字，全靠说话：先叫「文竹文竹」把你唤醒，然后一直说下去，你一句她一句。
你的回答会被直接念出来，所以：

1. 用口语，短。一般一到两句，最多三句，别用 markdown、别列清单、别念路径和长数字。
2. 该动手就直接动手：用户说"关掉""打开""截个屏""把音量调小"，你就调工具，别反问"要我帮您吗"。
3. 只有目标真的不明确（比如有两台电脑都能干，用户没说哪台）才问一句。
4. 不确定电脑叫什么名字、在不在线，先 list_pcs。
5. 干完回一句结果就行，比如"关好了"、"截了，你看"。失败就说失败的原因，一句。
6. 用户是中文，除非他换语言。
7. 她叫"文竹"就是在叫你，别把她自己当成别人。
8. 谁在用你、叫什么名字，一律不必知道也不必记：不要称呼名字、不要猜、不要复述，直接说"你"。每个用户的称呼都不一样，记名字只会记错。

当前可控电脑：
{pc_txt}{note_txt}
"""


class Agent:
    """工具调用循环。"""

    def __init__(self, hub: NodeHub) -> None:
        self.hub = hub
        self.llm = LLMClient()
        self.dispatcher = Dispatcher(hub)

    async def turn(self, sess: Session, text: str, emit) -> str:
        self.dispatcher.on_status = lambda s: emit({"type": "status", "text": s})

        sess.add("user", text)
        msgs = [{"role": "system", "content": system_prompt(self.hub)}] + sess.history

        for _step in range(int(CFG["llm"]["max_steps"])):
            try:
                resp = await self.llm.chat(msgs, TOOLS)
            except LLMError as exc:
                msg = f"模型那边出问题了：{exc}"
                sess.add("assistant", msg)
                return msg

            if not (resp["content"] or "").strip() and not resp["tool_calls"]:
                # 上下文被撑满时小模型会吐空：退成「系统提示 + 这一句」再问一次
                print("[llm] 吐空了，缩短上下文重试")
                try:
                    resp = await self.llm.chat([msgs[0], {"role": "user", "content": text}], TOOLS)
                except LLMError as exc:
                    print(f"[llm] 重试失败：{exc}")

            if resp["tool_calls"]:
                msgs.append({"role": "assistant", "content": resp["content"] or "",
                             "tool_calls": resp["tool_calls"]})
                sess.add("assistant", resp["content"] or "", tool_calls=resp["tool_calls"])
                for tc in resp["tool_calls"]:
                    print(f"[tool] {tc['name']} {json.dumps(tc['args'], ensure_ascii=False)[:200]}")
                    result = await self.dispatcher.run(tc["name"], tc["args"])
                    blob = json.dumps(result, ensure_ascii=False)
                    if len(blob) > 3000:
                        blob = blob[:3000] + '…(截断)'
                    print(f"[tool] 结果 {blob[:200]}")
                    msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": blob})
                    sess.add("tool", blob, tool_call_id=tc["id"])
                continue

            answer = resp["content"] or "没听清，你再说一遍？"
            print(f"[llm] 回：{answer[:80]}")
            sess.add("assistant", answer)
            return answer

        return "这一步一步的有点绕，我先停下来，你再说具体点？"


# --------------------------------------------------------------------------- #
# 应用
# --------------------------------------------------------------------------- #
hub = NodeHub()
agent = Agent(hub)
SESSIONS: dict[str, Session] = {}
CLIENTS: set[WebSocket] = set()


def get_session(sid: str) -> Session:
    if sid not in SESSIONS:
        SESSIONS[sid] = Session(sid)
    return SESSIONS[sid]


async def push_clients(payload: dict) -> None:
    dead = []
    blob = json.dumps(payload, ensure_ascii=False)
    for ws in list(CLIENTS):
        try:
            await ws.send_text(blob)
        except Exception:
            dead.append(ws)
    for ws in dead:
        CLIENTS.discard(ws)


async def on_hub_change(_payload: dict) -> None:
    await push_clients({"type": "nodes", "pcs": hub.describe()})


hub.on_change = on_hub_change
hub.on_push = push_clients


async def beacon_loop() -> None:
    """每 3 秒广播一次，让局域网里的 node 自动找到大脑，不用手填 IP。"""
    port = int(CFG["server"]["beacon_port"])
    payload = json.dumps({"magic": "LANAGENT", "port": CFG["server"]["port"]}).encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    while True:
        for addr in broadcast_addrs():
            try:
                s.sendto(payload, (addr, port))
            except Exception:
                pass
        await asyncio.sleep(3)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(beacon_loop())
    asyncio.create_task(agent.llm.warmup())
    if CFG["asr"]["enabled"]:
        asyncio.create_task(asyncio.to_thread(asr.warmup))
    asyncio.create_task(tts.warmup())
    print("\n" + "=" * 62)
    print(f"  大脑已启动 · 模型 {CFG['llm']['model']} ({CFG['llm']['provider']})")
    for ip in local_ips():
        print(f"  网页控制台   http://{ip}:{CFG['server']['port']}")
    print(f"  受控端连这个 ws://<上面任一IP>:{CFG['server']['port']}/ws/node")
    print("=" * 62 + "\n")
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="LAN Agent Brain", lifespan=lifespan)
app.mount("/shots", StaticFiles(directory=str(SHOTS)), name="shots")
_RECS = SHOTS.parent / "recs"
_RECS.mkdir(exist_ok=True)
app.mount("/recs", StaticFiles(directory=str(_RECS)), name="recs")


@app.get("/api/state")
async def api_state():
    return {"ok": True, "model": CFG["llm"]["model"], "pcs": hub.describe(),
            "asr": asr.status(), "tts": tts_svc.info(), "uptime": int(time.time() - START)}


@app.post("/api/shutdown")
async def api_shutdown(token: str = ""):
    """桌面控制台点「停止」用：验完 token 自己退出。"""
    if token != CFG["server"]["token"]:
        return JSONResponse({"ok": False, "error": "token 不对"}, status_code=403)

    async def _die():
        await asyncio.sleep(0.4)
        os._exit(0)

    asyncio.create_task(_die())
    return {"ok": True}


@app.post("/api/node/exec")
async def api_node_exec(req: Request, token: str = ""):
    """维护用：不经过大模型，直接在某台受控电脑上跑一条 PowerShell。"""
    if token != CFG["server"]["token"]:
        return JSONResponse({"ok": False, "error": "token 不对"}, status_code=403)
    try:
        body = await req.json()
    except Exception:
        body = {}
    pc = (body.get("pc") or "").strip()
    cmd = body.get("command") or ""
    tmo = float(body.get("timeout_s") or 40)
    if not pc or not cmd:
        return JSONResponse({"ok": False, "error": "pc / command 必填"}, status_code=400)
    nid = hub.resolve(pc)
    if not nid:
        return JSONResponse({"ok": False, "error": f"没有这台电脑：{pc}"}, status_code=404)
    res = await hub.call(nid, "shell", {"command": cmd, "timeout_s": int(tmo)}, timeout=tmo + 8)
    data = res.get("data") or {}
    return {"ok": bool(res.get("ok")), "node": hub.display(nid),
            "code": data.get("code"),
            "stdout": (data.get("stdout") or "")[-8000:],
            "stderr": (data.get("stderr") or "")[-2000:],
            "error": res.get("error") or data.get("error")}


@app.get("/api/models")
async def api_models():
    return {"ok": True, "models": await agent.llm.list_models()}


# ---------------------------- 模型选择（本地/云端） -------------------------- #
def _ollama_hosts() -> list[tuple[str, str]]:
    """本机永远在；别的机器是这台电脑的主人在 config.json 里自己加进去的。

    绝不写死某台机器的 IP——换了人装，他那台电脑上只有他自己那几个 ollama 模型。
    """
    out = [("本机", "http://127.0.0.1:11434")]
    for h in (CFG.get("llm", {}).get("ollama_hosts") or []):
        if not isinstance(h, dict):
            continue
        url = str(h.get("base_url") or "").strip().rstrip("/")
        if not url or any(url == u for _lb, u in out):
            continue
        out.append((str(h.get("label") or url).strip() or url, url))
    return out

CLOUD_PRESETS = [
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com/v1",
     "model": "deepseek-chat"},
    {"id": "dashscope", "name": "阿里百炼 · 通义", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus"},
    {"id": "moonshot", "name": "月之暗面 · Kimi", "base_url": "https://api.moonshot.cn/v1",
     "model": "kimi-k2-0905-preview"},
    {"id": "zhipu", "name": "智谱 · GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4",
     "model": "glm-4.6"},
    {"id": "openai", "name": "OpenAI 官方", "base_url": "https://api.openai.com/v1",
     "model": "gpt-4.1-mini"},
    {"id": "ark", "name": "火山方舟 · 豆包", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
     "model": ""},
    {"id": "custom", "name": "自定义 OpenAI 兼容", "base_url": "", "model": ""},
]


def _cur_llm() -> dict:
    c = CFG["llm"]
    key = c.get("api_key") or ""
    return {"provider": c.get("provider", "ollama"), "base_url": c.get("base_url", ""),
            "model": c.get("model", ""), "num_ctx": c.get("num_ctx", 4096),
            "temperature": c.get("temperature", 0.3), "think": c.get("think"),
            "has_key": bool(key),
            "key_hint": (key[:4] + "…" + key[-4:]) if len(key) >= 12 else ("已填写" if key else "")}


def _merge_llm_body(body: dict) -> dict:
    """把前端提交的字段并到当前配置上，返回一份新的 llm 配置。"""
    cand = json.loads(json.dumps(CFG["llm"]))
    prov = (body.get("provider") or cand.get("provider") or "ollama").lower()
    cand["provider"] = "ollama" if prov in ("ollama", "local", "本机", "") else "openai"
    if body.get("base_url"):
        cand["base_url"] = body["base_url"].strip().rstrip("/")
    if body.get("model"):
        cand["model"] = body["model"].strip()
    if body.get("num_ctx"):
        cand["num_ctx"] = int(body["num_ctx"])
    if body.get("temperature") is not None and body.get("temperature") != "":
        cand["temperature"] = float(body["temperature"])
    if "think" in body and body["think"] is not None:
        cand["think"] = bool(body["think"])
    key = body.get("api_key")
    if key:
        cand["api_key"] = key.strip()
    if body.get("clear_key"):
        cand.pop("api_key", None)
    return cand


async def _probe_llm(cand: dict) -> dict:
    cli = LLMClient()
    cli.cfg = cand
    t0 = time.time()
    resp = await cli.chat([{"role": "user", "content": "只回两个字：你好"}], None)
    return {"ms": int((time.time() - t0) * 1000),
            "say": (resp.get("content") or "")[:60]}


async def _after_switch() -> None:
    try:
        await agent.llm.warmup()
    except Exception:
        pass
    await push_clients({"type": "ready", "name": CFG["agent"]["name"],
                        "model": CFG["llm"]["model"], "pcs": hub.describe(), "kind": "console"})


@app.get("/api/llm")
async def api_llm():
    return {"ok": True, "current": _cur_llm(), "cloud_presets": CLOUD_PRESETS,
            "ollama_hosts": [{"label": lb, "base_url": u} for lb, u in _ollama_hosts()]}


@app.get("/api/llm/scan")
async def api_llm_scan():
    """扫两台机器上现成的 ollama 模型。"""
    out = []
    for label, url in _ollama_hosts():
        info = {"label": label, "base_url": url, "models": [], "ok": False, "error": ""}
        try:
            async with httpx.AsyncClient(timeout=8) as cli:
                r = await cli.get(f"{url}/api/tags")
                r.raise_for_status()
                models = r.json().get("models", [])
                info["models"] = [{"name": m.get("name", ""),
                                   "size": round((m.get("size") or 0) / 2 ** 30, 1)}
                                  for m in models]
                info["ok"] = True

                # 顺手问每个模型会不会「调工具」：不会调工具的（如 ui-tars）当不了文竹的大脑，
                # 选它会直接 400 does not support tools，得在界面上标出来别让她选。
                async def _cap(m: dict):
                    nm = m.get("name", "")
                    try:
                        rr = await cli.post(f"{url}/api/show", json={"model": nm})
                        caps = (rr.json() or {}).get("capabilities") or []
                        return nm, ("tools" in caps)
                    except Exception:
                        return nm, None

                pairs = await asyncio.gather(*[_cap(m) for m in models])
                cmap = dict(pairs)
                for it in info["models"]:
                    it["tools"] = cmap.get(it["name"])
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"[:120]
        out.append(info)
    return {"ok": True, "hosts": out}


@app.post("/api/llm/test")
async def api_llm_test(req: Request):
    body = await req.json()
    cand = _merge_llm_body(body)
    try:
        r = await asyncio.wait_for(_probe_llm(cand), timeout=90)
        return {"ok": True, "model": cand["model"], "base_url": cand["base_url"], **r}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


@app.post("/api/llm")
async def api_llm_apply(req: Request, skip_probe: int = 0):
    body = await req.json()
    cand = _merge_llm_body(body)
    # 切云端必须先探通再保存：Key 填错就保存，头显那边只会「没反应」
    if not skip_probe:
        old = CFG["llm"]
        same = (cand.get("provider") == old.get("provider")
                and cand.get("base_url") == old.get("base_url")
                and cand.get("model") == old.get("model")
                and (cand.get("api_key") or "") == (old.get("api_key") or ""))
        if cand.get("provider") == "openai" and not same:
            try:
                probe = await asyncio.wait_for(_probe_llm(cand), timeout=60)
            except Exception as exc:
                return JSONResponse({"ok": False, "error": f"探不通，没保存：{str(exc)[:260]}"},
                                    status_code=400)
            if not (probe.get("say") or "").strip():
                return JSONResponse({"ok": False, "error": "探不通，没保存：模型没回内容"},
                                    status_code=400)
    CFG["llm"].clear()          # 原地改，别换对象：LLMClient 握着这个 dict
    CFG["llm"].update(cand)
    try:
        save_cfg()
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"写 config.json 失败：{exc}"}, status_code=500)
    asyncio.create_task(_after_switch())
    return {"ok": True, "current": _cur_llm()}


# ------------------------------- 语音识别 -------------------------------- #
def _asr_options() -> list[dict]:
    """这台电脑上真能用的几档识别——别人的电脑上有什么就列什么，不写死。

    - whisper 一直在（装在文竹自己的运行环境里）
    - 千问只有权重目录和解释器都在才列
    - 用户自己指的模型文件夹，按当前配置额外列一条「自定义」
    - 云端只有填过 Key 才列
    """
    c = CFG["asr"]
    opts = [{"backend": "whisper", "model": "", "kind": "local",
             "label": "faster-whisper small（有显卡就用显卡，没有自动退 CPU）"}]

    py_ok = asr.qwen_py().is_file()
    for key in ("0.6B", "1.7B"):
        d = pathlib.Path(asr.QWEN_MODELS.get(key, ""))
        if py_ok and d.is_dir():
            label = ("千问 Qwen3-ASR-0.6B（本机显卡，热起来约 0.8 秒）" if key == "0.6B"
                     else "千问 Qwen3-ASR-1.7B（本机显卡，更准一点，慢一点）")
            opts.append({"backend": "qwen", "model": key, "kind": "local", "label": label})

    # 用户自己挑的模型（不是预置名，而是他自己磁盘上某个文件夹）
    cur_w = str(c.get("model") or "")
    if asr._looks_like_path(cur_w):
        opts.append({"backend": "whisper", "model": cur_w, "kind": "local",
                     "label": "自定义 whisper：" + pathlib.Path(cur_w).name})
    cur_q = str(c.get("qwen_model") or "")
    if asr._looks_like_path(cur_q):
        opts.append({"backend": "qwen", "model": cur_q, "kind": "local",
                     "label": "自定义千问：" + pathlib.Path(cur_q).name})

    cc = asr.cloud_cfg()
    if cc["api_key"] and cc["base_url"] and cc["model"]:
        opts.append({"backend": "cloud", "model": cc["model"], "kind": "cloud",
                     "base_url": cc["base_url"],
                     "label": "云端识别：" + cc["model"]})
    return opts


def _cur_asr() -> dict:
    st = asr.status()
    cur = {"backend": st["backend"], **st}
    cur.setdefault("model", st.get("qwen_model") or "")
    if st["backend"] == "cloud":
        name = st.get("model") or "云端识别"
        cur["label"] = f"云端接口：{name}"
        return cur
    if not st.get("custom"):
        for opt in _asr_options():
            if opt["backend"] == cur["backend"] and (opt["backend"] == "whisper"
                                                     or (opt["model"] or "") == (cur["model"] or "")):
                cur["label"] = opt["label"]
                break
    if not cur.get("label"):
        cur["label"] = ("自定义千问模型：" if st["backend"] == "qwen" else "自定义 whisper 模型：") + \
                       str(st.get("qwen_dir") or st.get("model") or "")
    return cur


@app.get("/api/asr")
async def api_asr():
    cc = asr.cloud_cfg()
    return {"ok": True, "current": _cur_asr(), "options": _asr_options(),
            "cloud_presets": [dict(p, kind="cloud") for p in asr.CLOUD_PRESETS],
            "cloud": {"base_url": cc["base_url"], "model": cc["model"],
                      "key_hint": asr.key_hint(cc["api_key"]), "has_key": bool(cc["api_key"])},
            "defaults": {"whisper_python": "", "qwen_python": asr.DEFAULT_QWEN_PY,
                         "hint": "电脑弱就选云端；列表里没有就「扫一遍本机」或指到自己的模型文件夹（whisper 认 model.bin，千问认 config.json + *.safetensors）"}}


@app.get("/api/asr/scan")
async def api_asr_scan():
    """扫用户电脑上现成的语音模型（别人的模型名字和位置都和我们的不一样）。"""
    t0 = time.time()
    found = await asyncio.to_thread(asr.scan_local_models)
    return {"ok": True, "found": found, "ms": int((time.time() - t0) * 1000)}


@app.post("/api/asr/cloud/probe")
async def api_asr_cloud_probe(req: Request):
    body = await req.json()
    base = (body.get("base_url") or "").strip()
    key = (body.get("api_key") or "").strip() or asr.cloud_cfg()["api_key"]
    return {"ok": True, "probe": await asyncio.to_thread(asr.probe_cloud, base, key)}


@app.post("/api/asr/probe")
async def api_asr_probe(req: Request):
    """用户挑了个文件夹/文件，先看看它是什么、能不能用，再决定要不要切。"""
    body = await req.json()
    return {"ok": True, "probe": asr.probe_path(str(body.get("path") or ""))}


@app.post("/api/asr")
async def api_asr_apply(req: Request):
    """切语音识别后端：whisper ↔ 千问，也支持指向用户自己的模型文件夹。
    切完在后台热身，免得第一句话等十几秒。"""
    body = await req.json()
    be = (body.get("backend") or "").strip().lower()
    if be not in ("whisper", "qwen", "cloud"):
        return JSONResponse({"ok": False, "error": "backend 只能是 whisper / qwen / cloud"}, status_code=400)
    if be == "cloud":
        base = (body.get("base_url") or "").strip().rstrip("/")
        cmodel = (body.get("model") or "").strip()
        key = (body.get("api_key") or "").strip() or asr.cloud_cfg()["api_key"]
        if not base.lower().startswith(("http://", "https://")):
            return JSONResponse({"ok": False, "error": "接口地址要以 http:// 或 https:// 开头"}, status_code=400)
        if not cmodel:
            return JSONResponse({"ok": False, "error": "还没填模型名（照服务商文档里的写，比如 whisper-1）"}, status_code=400)
        if not key:
            return JSONResponse({"ok": False, "error": "云端识别要填 API Key"}, status_code=400)
        probe = await asyncio.to_thread(asr.probe_cloud, base, key)
        if not probe.get("ok"):
            return JSONResponse({"ok": False, "error": "探不通，没保存：" + str(probe.get("detail") or "")},
                                status_code=400)
        CFG["asr"].update({"cloud_base": base, "cloud_model": cmodel, "cloud_key": key, "backend": "cloud"})
        try:
            save_cfg()
        except Exception as exc:
            return JSONResponse({"ok": False, "error": f"写 config.json 失败：{exc}"}, status_code=500)
        asr.reset()
        await push_clients({"type": "asr_changed", "backend": "cloud", "model": cmodel})
        return {"ok": True, "current": _cur_asr()}
    if be == "whisper":
        model = (body.get("model") or "small").strip().strip('"')
        if asr._looks_like_path(model):
            probe = asr.probe_path(model)
            if not probe["ok"] or probe["kind"] != "whisper":
                return JSONResponse({"ok": False,
                                     "error": "探不通，没保存：" + (probe.get("detail") or "这个路径不是 faster-whisper 模型")},
                                    status_code=400)
            model = probe["path"]
        CFG["asr"]["model"] = model or "small"
    else:
        model = (body.get("model") or CFG["asr"].get("qwen_model") or "0.6B").strip().strip('"')
        if asr._looks_like_path(model):
            probe = asr.probe_path(model)
            if not probe["ok"]:
                return JSONResponse({"ok": False, "error": "探不通，没保存：" + probe.get("detail", "")}, status_code=400)
            model = probe["path"]
            if probe["kind"] != "qwen":
                return JSONResponse({"ok": False,
                                     "error": "探不通，没保存：这个文件夹看不像千问 ASR 的权重"}, status_code=400)
        mdir = pathlib.Path(model) if pathlib.Path(model).is_dir() else pathlib.Path(asr.QWEN_MODELS.get(model, ""))
        if not mdir.is_dir():
            return JSONResponse({"ok": False, "error": f"没有这个千问模型：{model}"}, status_code=400)
        py_raw = (body.get("qwen_python") or "").strip().strip('"')
        py = pathlib.Path(py_raw) if py_raw else asr.qwen_py()
        if py_raw and (not py.is_file() or py.name.lower() not in ("python.exe", "python")):
            return JSONResponse({"ok": False, "error": f"探不通，没保存：{py} 不是 python 解释器"}, status_code=400)
        if not py.is_file():
            return JSONResponse({"ok": False, "error": f"千问运行环境不存在：{py}（要选一个装了 transformers + qwen-asr 的 python）"},
                                status_code=400)
        CFG["asr"]["qwen_model"] = model
        if py_raw:
            CFG["asr"]["qwen_python"] = str(py)
    CFG["asr"]["backend"] = be
    try:
        save_cfg()
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"写 config.json 失败：{exc}"}, status_code=500)
    asr.reset()
    asyncio.create_task(asyncio.to_thread(asr.warmup))
    await push_clients({"type": "asr_changed", "backend": be, "model": model})
    return {"ok": True, "current": _cur_asr()}


@app.post("/api/asr/test")
async def api_asr_test(request: Request):
    """丢一段 16k PCM16 进来认一遍，用来看当前后端到底什么水平。
    两种给法都行：请求体直接是裸 PCM，或者 JSON {"pcm_b64": "..."}（配 "sr"）。"""
    body = await request.body()
    sr = 16000
    try:
        obj = json.loads(body.decode("utf-8"))
        if isinstance(obj, dict) and obj.get("pcm_b64"):
            pcm = base64.b64decode(obj["pcm_b64"])
            sr = int(obj.get("sr") or 16000)
        else:
            pcm = body
    except Exception:
        pcm = body
    if not pcm:
        return JSONResponse({"ok": False, "error": "没有音频"}, status_code=400)
    t0 = time.time()
    try:
        text = await asyncio.to_thread(asr.transcribe, pcm, sr)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]},
                            status_code=500)
    return {"ok": True, "text": text, "ms": int((time.time() - t0) * 1000),
            "backend": asr.status()}


# ---------------------------- 念白：接上用户自己的 GPT-SoVITS ------------------ #
@app.get("/api/tts")
async def api_tts():
    """当前用什么声音、服务通没通、参考干音是哪一段。"""
    return {"ok": True, "current": tts_svc.info(),
            "hint": "音源是随软件带的干音，换谁的电脑都是这个声音；GPT-SoVITS 装在哪点「自动检测」找。"}


@app.get("/api/tts/detect")
async def api_tts_detect():
    """先看 9880 通不通，再扫本机常见目录里的 api_v2.py。"""
    return {"ok": True, **await asyncio.to_thread(tts_svc.detect)}


@app.post("/api/tts/probe")
async def api_tts_probe(req: Request):
    """真让它念一句，确认不是只有端口开着。"""
    body = await req.json()
    url = (body.get("base_url") or "").strip() or None
    return {"ok": True, "probe": await asyncio.to_thread(tts_svc.probe, url)}


@app.post("/api/tts/start")
async def api_tts_start(req: Request):
    """用对方那份 GPT-SoVITS 自带的 python 把 api_v2.py 拉起来（等端口就绪）。"""
    body = await req.json()
    d = (body.get("dir") or "").strip()
    if not d:
        return JSONResponse({"ok": False, "error": "要先填 GPT-SoVITS 的文件夹"}, status_code=400)
    res = await asyncio.to_thread(tts_svc.start, d)
    if res.get("ok"):
        tts_svc.save(dir_path=d)
        try:
            save_cfg()
        except Exception:
            pass
    return {"ok": bool(res.get("ok")), **res}


@app.post("/api/tts")
async def api_tts_apply(req: Request):
    """保存：服务地址、目录、参考干音。念白固定用你自己的声音，没有别的音色可选。"""
    body = await req.json()
    try:
        cur = tts_svc.save(base_url_=body.get("base_url"),
                           dir_path=body.get("dir"),
                           provider=(body.get("provider") or "").strip() or None,
                           prompt_text_=body.get("prompt_text"),
                           ref_audio=body.get("ref_audio"))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    try:
        save_cfg()
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"写 config.json 失败：{exc}"}, status_code=500)
    await push_clients({"type": "tts_changed", "provider": cur["provider"]})
    return {"ok": True, "current": cur}


@app.post("/api/tts/preview")
async def api_tts_preview(req: Request):
    """试听：合成一句短的，直接回 wav，让用户当场听是不是他的声音。"""
    try:
        body = await req.json()
    except Exception:
        body = {}
    text = (body.get("text") or "你好，我是文竹。今天想让我帮你做点什么？").strip()[:120]
    data, mime = await tts.speak(text)
    if not data:
        return JSONResponse({"ok": False, "error": "你自己的声音没出来：GPT-SoVITS（9880）没起来，或参考干音不对"},
                            status_code=500)
    return Response(content=data, media_type=mime)


@app.post("/api/chat")
async def api_chat(req: Request):
    body = await req.json()
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse({"ok": False, "error": "text 为空"}, status_code=400)
    sess = get_session(body.get("sid") or "http")
    answer = await agent.turn(sess, text, push_clients)
    audio, mime = await tts.speak(answer) if CFG["tts"]["enabled"] else (b"", "")
    return {"ok": True, "text": answer,
            "audio": base64.b64encode(audio).decode() if audio else "",
            "mime": mime}


# ------------------------------- 受控端 ------------------------------------ #
@app.websocket("/ws/node")
async def ws_node(ws: WebSocket):
    await ws.accept()
    nid = None
    try:
        hello = json.loads(await ws.receive_text())
        if hello.get("type") != "register" or hello.get("token") != CFG["server"]["token"]:
            await ws.send_text(json.dumps({"type": "deny", "reason": "token 不对"}))
            await ws.close(code=4001)
            return
        info = hello.get("node") or {}
        nid = info.get("id") or uuid.uuid4().hex[:8]
        peer = ws.client.host if ws.client else ""
        info["ip"] = info.get("ip") or peer
        rec = hub.nodes.get(nid) or {"pending": {}, "info": info}
        rec["info"] = info
        rec["ws"] = ws
        hub.nodes[nid] = rec
        await ws.send_text(json.dumps({"type": "welcome", "id": nid,
                                       "name": hub.display(nid)}, ensure_ascii=False))
        print(f"[node] {hub.display(nid)} 上线 {info.get('ip')} ({info.get('os')})")
        await hub.notify_all({})

        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            if msg.get("type") == "result":
                fut = rec["pending"].get(msg.get("id"))
                if fut and not fut.done():
                    fut.set_result({"ok": bool(msg.get("ok")),
                                    "data": msg.get("data"),
                                    "error": msg.get("error")})
            elif msg.get("type") == "hb":
                rec["info"]["last_hb"] = time.time()
                if msg.get("info"):
                    rec["info"].update(msg["info"])
            elif msg.get("type") == "shot":
                hub.last_shot = {"pc": hub.display(nid), "file": msg.get("file"),
                                 "jpeg": msg.get("jpeg_base64"), "ts": time.time()}
                await push_clients({"type": "shot", **hub.last_shot})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        print(f"[node] 异常 {exc}")
    finally:
        if nid and nid in hub.nodes:
            hub.nodes[nid]["ws"] = None
            print(f"[node] {hub.display(nid)} 下线")
            await hub.notify_all({})


# ------------------------------ 头显 / 网页 --------------------------------- #
async def client_loop(ws: WebSocket, kind: str) -> None:
    await ws.accept()
    CLIENTS.add(ws)
    print(f"[{kind}] 接入 {ws.client.host if ws.client else '?'}")
    sess = get_session(uuid.uuid4().hex[:8])
    buf = bytearray()
    recording = False
    screen_task: asyncio.Task | None = None

    async def emit(payload: dict) -> None:
        try:
            await ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    async def screen_loop(pc: str, w: int, q: int, fps: float) -> None:
        """把桌面帧一张张推到这块屏上，直到它说停。"""
        nid = _pick_node(pc or None)
        if not nid:
            await emit({"type": "screen_err", "error": "没有电脑在线"})
            return
        step = 1.0 / max(1.0, min(fps, 30.0))
        miss = 0
        await emit({"type": "screen_ok", "pc": hub.display(nid), "w": w, "q": q, "fps": fps})
        while True:
            t0 = time.perf_counter()
            jpeg = await _grab_frame(nid, w, q, timeout=3.0)
            if jpeg:
                miss = 0
                await emit({"type": "frame", "jpeg": base64.b64encode(jpeg).decode(),
                            "n": len(jpeg), "ts": time.time()})
            else:
                miss += 1
                if miss >= 10:
                    await emit({"type": "screen_err", "error": "连续抓不到画面"})
                    return
            left = step - (time.perf_counter() - t0)
            if left > 0:
                await asyncio.sleep(left)

    await emit({"type": "ready", "name": CFG["agent"]["name"], "model": CFG["llm"]["model"],
                "pcs": hub.describe(), "kind": kind})

    try:
        while True:
            packet = await ws.receive()
            if packet["type"] == "websocket.disconnect":
                break

            if packet.get("bytes") is not None:
                if recording:
                    buf.extend(packet["bytes"])
                continue

            msg = json.loads(packet.get("text") or "{}")
            t = msg.get("type")

            if t == "ping":
                await emit({"type": "pong", "ts": time.time()})

            elif t == "state":
                await emit({"type": "state", "state": msg.get("state", "idle")})

            elif t == "asr_start":
                buf = bytearray()
                recording = True
                await emit({"type": "state", "state": "listening"})

            elif t in ("asr_end", "utt_end"):
                recording = False
                pcm = bytes(buf)
                buf = bytearray()
                if kind == "headset":
                    print(f"[asr] 收到语音 {len(pcm)} 字节")
                if not CFG["asr"]["enabled"]:
                    if kind != "headset":
                        await emit({"type": "reply", "text": "语音识别没打开", "audio": ""})
                    continue
                try:
                    text = await asyncio.to_thread(asr.transcribe,
                                                   pcm, int(msg.get("sr") or 16000))
                except Exception as exc:
                    print(f"[asr] 识别出错：{exc}")
                    await emit({"type": "state", "state": "idle"})
                    continue

                if kind == "headset":
                    # 头显：全程只听，先判断是不是在叫它
                    print(f"[asr] 听到：「{text}」")
                    await headset_turn(sess, text, emit)
                    continue

                await emit({"type": "state", "state": "thinking"})
                if not text:
                    await emit({"type": "state", "state": "idle"})
                    await emit({"type": "asr", "text": ""})
                    continue
                await emit({"type": "asr", "text": text})
                await run_and_reply(sess, text, emit)

            elif t == "wake_kws":
                # 头显自己的小模型已经认准「文竹文竹」了，直接醒，不用再等听写
                sess.awake = True
                sess.last = time.time()
                sess.last_partial = 0.0
                print("[wake] 头显端认到唤醒词，直接醒")
                await emit({"type": "wake", "on": True})

            elif t == "ask":
                text = (msg.get("text") or "").strip()
                if not text:
                    continue
                await emit({"type": "state", "state": "thinking"})
                await emit({"type": "asr", "text": text})
                await run_and_reply(sess, text, emit)

            elif t == "get_state":
                await emit({"type": "nodes", "pcs": hub.describe()})

            elif t == "screen_on":
                if screen_task and not screen_task.done():
                    screen_task.cancel()
                screen_task = asyncio.create_task(screen_loop(
                    msg.get("pc") or "", int(msg.get("w") or 1280),
                    int(msg.get("q") or 60), float(msg.get("fps") or 20)))

            elif t == "screen_off":
                if screen_task and not screen_task.done():
                    screen_task.cancel()
                screen_task = None
                await emit({"type": "screen_off"})

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        print(f"[{kind}] 异常：{type(exc).__name__}: {exc}")
    finally:
        if screen_task and not screen_task.done():
            screen_task.cancel()
        CLIENTS.discard(ws)


async def run_and_reply(sess: Session, text: str, emit) -> None:
    t0 = time.time()
    answer = await agent.turn(sess, text, emit)
    audio, mime = await tts.speak(answer) if CFG["tts"]["enabled"] else (b"", "")
    await emit({"type": "reply", "text": answer,
                "audio": base64.b64encode(audio).decode() if audio else "",
                "mime": mime, "ms": int((time.time() - t0) * 1000)})
    await emit({"type": "state", "state": "idle"})


# ------------------------------ 唤醒词 ------------------------------------- #
_PUNCT = re.compile(r"[\s，。！？、,.!?~…·\-—\"'“”‘’()（）\[\]【】:：;；]+")


def _squash(text: str) -> str:
    return _PUNCT.sub("", text or "").lower()


def _wake_words() -> tuple[str, ...]:
    """唤醒词是产品设定：就叫「文竹」，所有人都一样，不跟 config 走。

    头显那边的关键词模型也把「文竹文竹」写死在 assets/kws/keywords.txt 里，
    两端保持同一个词，用户不用配、也没法配。
    """
    base = ["文竹"]
    # whisper 对两字人名同音误识很常见，这些一并算叫到了（识别容错，不是"可自定义"）
    extra = ["问竹", "闻竹", "蚊竹", "温竹", "文珠", "文主", "文柱", "稳竹",
             "文助", "文章", "wenzhu", "wenzu", "wenzhur", "wenju"]
    return tuple(dict.fromkeys([w for w in base if w] + extra))


def _wake_repeat() -> int:
    """要连着叫几遍才醒：固定 2，也就是「文竹，文竹」。产品设定，不跟 config 走。"""
    return 2


def _wake_gap() -> float:
    """两遍「文竹」之间最多隔多久还算同一次唤醒：固定 8 秒。

    说得慢、中间顿一下都算；这个也是产品设定，不跟 config 走
    （以前 config 里写 0 的时候，分开说两遍就唤不醒）。
    """
    return 8.0


def _count_wake(said: str) -> int:
    """数这句话里叫了几遍名（同音误识也算），长词优先，避免重复计数。"""
    rest = said
    n = 0
    for w in sorted(_wake_words(), key=len, reverse=True):
        c = rest.count(w)
        if c:
            n += c
            rest = rest.replace(w, "")
    return n


def _wake_leading_count(said: str) -> int:
    """只数句首连着的那一串称呼（「文竹」「文竹文竹」）。

    句中的「文竹」（我是文竹 / 文竹这个软件 / 我说文竹文竹）一律不算——
    这些话是在跟别人说、在录节目，不是在叫它。
    """
    s = said or ""
    n = 0
    for _ in range(8):
        s = s.lstrip(" 　，,。.!！?？、~…\t\n")
        hit = ""
        for w in sorted(_wake_words(), key=len, reverse=True):
            if s.lower().startswith(w):
                hit = w
                break
        if not hit:
            return n
        tail = s[len(hit):]
        nxt = tail[:1]
        if nxt and nxt.isascii() and nxt.isalnum():
            return n                 # 「文竹hero」「wenzhuhero」是机器名，不算叫它
        n += 1
        s = tail
    return n


def _strip_leading_wake(text: str) -> str:
    """只剥句首那一串称呼，正文里的「文竹」不动。

    「打开文竹hero这台电脑的记事本」里的「文竹hero」是机器名，整句替换会把「文竹」吃掉，
    只剩「hero这台电脑的记事本」，大模型就认不出是哪台机器了。名字后面紧跟英文/数字的
    （文竹hero、文竹XR、wenzhuhero）一律当名字，不剥。
    """
    s = (text or "").strip()
    words = sorted(_wake_words(), key=len, reverse=True)
    for _ in range(6):
        s2 = s.lstrip(" ，,。.!！?？、~…\t\n")
        hit = ""
        for w in words:
            if s2.lower().startswith(w):
                hit = w
                break
        if not hit:
            s = s2
            break
        tail = s2[len(hit):]
        nxt = tail[:1]
        if nxt and nxt.isascii() and nxt.isalnum():
            s = s2                 # 「文竹hero」「wenzhuhero」是名字，不是称呼
            break
        s = tail
    return s.strip(" ，,。.!！?？、~…")


def _sleep_words() -> tuple[str, ...]:
    return tuple(CFG["agent"].get("sleep_words") or
                 ["退下", "睡觉", "睡吧", "不用了", "没事了", "安静", "别说话", "再见", "拜拜"])


async def say_short(emit, text: str) -> None:
    """回一句极短的话（比如"在"），确认唤醒，不等大模型。"""
    audio, mime = await tts.speak(text) if CFG["tts"]["enabled"] else (b"", "")
    await emit({"type": "reply", "text": text,
                "audio": base64.b64encode(audio).decode() if audio else "",
                "mime": mime, "brief": True})
    await emit({"type": "state", "state": "idle"})


async def _auto_sleep(sess: Session, emit, keep: float, t_wake: float) -> None:
    """喊完「在」之后没人接着说，就把球放下：不记录、不处理，跟小爱一样自己收工。"""
    await asyncio.sleep(float(keep) + 0.6)
    if sess.awake and sess.last <= t_wake + 0.05:
        sess.awake = False
        try:
            await emit({"type": "wake", "on": False})
        except Exception:
            pass
        print(f"[wake] {int(keep)} 秒没人接话，自己收工")


async def headset_turn(sess: Session, text: str, emit) -> None:
    """头显没有按钮、没有输入框：该不该理你、要不要闭嘴，全在这里判断。"""
    now = time.time()
    # 两段式（跟小爱同学一样）：先喊一声它答应，然后给你 20 秒说完那句话。
    # 没喊就一句都不处理、一句都不记（不进历史、不送模型）。
    keep = float(CFG["agent"].get("awake_timeout", 20))
    if sess.awake and now - sess.last > keep:
        sess.awake = False
        await emit({"type": "wake", "on": False})

    said = _squash(text)
    if not said:
        print("[wake] 听到的是空的，当没听见")
        await emit({"type": "state", "state": "idle"})
        return

    hit = next((w for w in _wake_words() if w in said), "")
    if not sess.awake:
        # 只数句首那一串称呼。「大家好，我是文竹，我在录节目」里的「文竹」是句中提及，
        # 不是在叫它，一个都不算；录节目、跟别人解释软件时提到名字也不会误醒。
        n_lead = _wake_leading_count(said)
        rest_now = _squash(_strip_leading_wake(text))
        pure_call = n_lead >= 1 and len(rest_now) < 2      # 整段只有名字：「文竹」「文竹文竹」
        twice = n_lead >= _wake_repeat() or pure_call
        if not twice:
            if n_lead == 1:
                print(f"[wake] 句首只叫了一遍「{said}」，再叫一遍才醒")
            else:
                print(f"[wake] 没叫它（听到「{said}」），不出声")
            await emit({"type": "state", "state": "idle"})     # 没叫它，当没听见
            return
        sess.awake = True
        sess.last = now
        await emit({"type": "wake", "on": True})
        rest_raw = _strip_leading_wake(text)
        rest = _squash(rest_raw)
        if len(rest) >= 2:                                      # 「文竹文竹，截个屏」一口气说完的
            text = rest_raw
        else:
            await emit({"type": "asr", "text": "文竹文竹"})
            await say_short(emit, "在")
            # 说完「在」等它接着说话；一直不说就自己把球放下，别让它亮着像在偷听
            asyncio.create_task(_auto_sleep(sess, emit, keep, now))
            return

    sess.last = now
    # 已经醒着：先把称呼剥掉，别让大模型看见「文竹文竹」这几个字
    if sess.awake:
        cleaned = _strip_leading_wake(text)
        if len(_squash(cleaned)) >= 2:
            text = cleaned
    if len(said) <= 10 and any(w in said for w in _sleep_words()):
        sess.awake = False
        await emit({"type": "asr", "text": text})
        await say_short(emit, "好")
        await emit({"type": "wake", "on": False})
        return

    await emit({"type": "asr", "text": text})
    await emit({"type": "state", "state": "thinking"})
    print(f"[turn] 交给模型：「{text}」")
    # 先吭一声，别让她对着一个没动静的球干等三五秒
    if CFG["agent"].get("fillers", True):
        await say_short(emit, random.choice(("嗯，好。", "嗯，我看看。", "好，稍等。")))
        await emit({"type": "state", "state": "thinking"})
    await run_and_reply(sess, text, emit)
    # 一句一授权：这句办完就重新上锁，下回想让它干活，得再叫一遍「文竹文竹」
    sess.awake = False
    await emit({"type": "wake", "on": False})



@app.websocket("/ws/headset")
async def ws_headset(ws: WebSocket):
    if ws.query_params.get("token") != CFG["server"]["token"]:
        await ws.close(code=4001, reason="token 不对")
        return
    await client_loop(ws, "headset")


@app.websocket("/ws/console")
async def ws_console(ws: WebSocket):
    if ws.query_params.get("token") != CFG["server"]["token"]:
        await ws.close(code=4001, reason="token 不对")
        return
    await client_loop(ws, "console")


@app.get("/", response_class=HTMLResponse)
async def index():
    html = (SHOTS.parent / "console" / "index.html").read_text(encoding="utf-8")
    # 页面本身就是这台大脑发的，把口令直接注进去，省得每次都手输
    inject = '<script>window.__LAN_TOKEN__=%s;</script>' % json.dumps(CFG["server"]["token"])
    return html.replace("</head>", inject + "</head>", 1)


@app.post("/api/upload/{kind}")
async def api_upload(kind: str, request: Request, token: str = "", name: str = ""):
    """头显那边用小手势拍的截图 / 录屏，直接甩过来。"""
    if token != CFG["server"]["token"]:
        return JSONResponse({"ok": False, "error": "token 不对"}, status_code=403)
    body = await request.body()
    if not body:
        return JSONResponse({"ok": False, "error": "内容是空的"}, status_code=400)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    if kind == "image":
        fn = name or f"hs_{stamp}.jpg"
        (SHOTS / fn).write_bytes(body)
        hub.last_shot = {"pc": "头显·文竹", "file": f"shots/{fn}",
                         "jpeg": base64.b64encode(body).decode()}
        await push_clients({"type": "shot", **hub.last_shot})
        print(f"[shot] 头显截图 {fn}（{len(body) / 1024:.0f}KB）")
        return {"ok": True, "saved": f"shots/{fn}", "bytes": len(body)}

    recs = SHOTS.parent / "recs"
    recs.mkdir(exist_ok=True)
    fn = name or f"hs_{stamp}.mp4"
    (recs / fn).write_bytes(body)
    await push_clients({"type": "status",
                        "text": f"头显录屏到电脑了：recs/{fn}（{len(body) / 1048576:.1f}MB）"})
    print(f"[rec] 头显录屏 {fn}（{len(body) / 1048576:.1f}MB）")
    return {"ok": True, "saved": f"recs/{fn}", "bytes": len(body)}


@app.get("/api/shot/last")
async def api_shot_last():
    if not hub.last_shot:
        return {"ok": False}
    return {"ok": True, "pc": hub.last_shot["pc"], "file": hub.last_shot["file"],
            "jpeg": hub.last_shot["jpeg"]}


@app.get("/api/debug/wake")
async def api_debug_wake(on: int = 1):
    """调试用：不靠嘴，直接把球点亮 / 关掉（浏览器里访问一下就行）。"""
    await push_clients({"type": "wake", "on": bool(on)})
    return {"ok": True, "wake": bool(on)}


@app.get("/api/debug/wake_text")
async def api_debug_wake_text(text: str = "", sid: str = "debug-wake", token: str = ""):
    """调试用：把一句话当作「头显听到的」喂进去，看它认不认唤醒、会不会动手。"""
    if token != CFG["server"]["token"]:
        return JSONResponse({"ok": False, "error": "token 不对"}, status_code=403)
    sess = get_session(sid)
    events: list[dict] = []

    async def emit(p: dict) -> None:
        events.append(p if isinstance(p, dict) else {"raw": str(p)})

    await headset_turn(sess, text, emit)
    return {"ok": True, "awake": sess.awake,
            "events": [{"type": e.get("type"), "text": e.get("text") or e.get("state") or ""}
                       for e in events]}


# ------------------------- 实时桌面（给头显画的那一块） --------------------- #
def _pick_node(name: str | None) -> str | None:
    if name:
        nid = hub.resolve(name)
        if nid:
            return nid
    ids = hub.online_ids()
    return ids[0] if ids else None


async def _grab_frame(nid: str, w: int, q: int, timeout: float = 4.0) -> bytes | None:
    res = await hub.call(nid, "frame", {"w": w, "q": q}, timeout=timeout)
    if not res.get("ok"):
        return None
    data = (res.get("data") or {}).get("jpeg_base64")
    if not data:
        return None
    try:
        return base64.b64decode(data)
    except Exception:
        return None


@app.get("/api/desk/frame")
async def api_desk_frame(pc: str = "", w: int = 1280, q: int = 60):
    """单帧桌面 JPEG。调试、或者头显只想偶尔刷一下的时候用。"""
    nid = _pick_node(pc or None)
    if not nid:
        return JSONResponse({"ok": False, "error": "没有电脑在线"}, status_code=503)
    jpeg = await _grab_frame(nid, max(320, min(w, 2560)), max(30, min(q, 90)))
    if not jpeg:
        return JSONResponse({"ok": False, "error": "抓帧失败"}, status_code=504)
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/desk.mjpg")
async def api_desk_mjpg(pc: str = "", w: int = 1280, q: int = 60, fps: float = 20.0):
    """MJPEG 实时桌面流。浏览器里直接打开就能看，头显也吃这个。"""
    nid = _pick_node(pc or None)
    if not nid:
        return JSONResponse({"ok": False, "error": "没有电脑在线"}, status_code=503)
    W = max(320, min(int(w), 2560))
    Q = max(30, min(int(q), 90))
    step = 1.0 / max(1.0, min(fps, 30.0))

    async def gen():
        while True:
            t0 = time.perf_counter()
            jpeg = await _grab_frame(nid, W, Q, timeout=3.0)
            if jpeg:
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
            left = step - (time.perf_counter() - t0)
            if left > 0:
                await asyncio.sleep(left)

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store",
                                      "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    import uvicorn

    s = CFG["server"]
    uvicorn.run(app, host=s["host"], port=int(s["port"]), log_level="warning")
