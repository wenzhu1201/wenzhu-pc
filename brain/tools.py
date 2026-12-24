"""暴露给大模型的工具清单 + 执行分发。"""
from __future__ import annotations

import asyncio
import base64
import json
import pathlib
import socket
import time

from cfg import CFG, add_note

SHOTS = pathlib.Path(__file__).resolve().parent / "shots"
SHOTS.mkdir(exist_ok=True)

_PC = {"type": "string", "description": "目标电脑的名字（用 list_pcs 查到的 name）；填 all 表示所有在线电脑"}

TOOLS: list[dict] = [
    {"type": "function", "function": {
        "name": "list_pcs",
        "description": "列出当前局域网里所有可控的电脑，返回名字、在线状态、IP、当前前台窗口。不确定有哪几台电脑、或不确定名字怎么写时先调它。",
        "parameters": {"type": "object", "properties": {}, "required": []}}},

    {"type": "function", "function": {
        "name": "pc_shell",
        "description": "在那台电脑上执行一条 PowerShell 命令并返回输出。用于查询状态、批量操作、调用系统功能。危险命令（关机、删除）优先用 pc_power。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "command": {"type": "string", "description": "要执行的 PowerShell 命令"},
            "timeout_s": {"type": "integer", "description": "超时秒数，默认 30"},
        }, "required": ["pc", "command"]}}},

    {"type": "function", "function": {
        "name": "pc_open",
        "description": "在那台电脑上打开一个程序、文件、文件夹或网址。程序名用英文小名：word（Word 或 WPS 文字都能打开）、excel、ppt、pdf、notepad、calc、explorer、chrome；也可以给 D:\\\\影片 这种路径或 https:// 网址。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "target": {"type": "string", "description": "程序名 / 文件路径 / 网址"},
        }, "required": ["pc", "target"]}}},

    {"type": "function", "function": {
        "name": "pc_screenshot",
        "description": "给那台电脑截屏，保存到大脑的 shots 目录，并把缩略图推给头显和网页控制台。返回保存的文件名和屏幕分辨率。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "save_as": {"type": "string", "description": "可选，文件名（不含扩展名）"},
        }, "required": ["pc"]}}},

    {"type": "function", "function": {
        "name": "pc_ui",
        "description": "看界面控件 / 按名字点控件（要操作任何按钮、菜单、标签、列表项都用它，别凭坐标猜）。action=list：列出当前前台窗口里可点的控件（名字+中心坐标）；action=click：按控件名精确点击，给的 name 先在前台窗口找，找不到会自动去整个桌面找，所以任务栏的「开始」也能点。要知道某个软件里有哪些按钮，先用 list。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "action": {"type": "string", "enum": ["list", "click"]},
            "name": {"type": "string", "description": "click 时必填：控件名字，例如 开始 / 打开 / 保存 / 确定"},
            "type": {"type": "string", "description": "可选：限定控件类型，例如 Button / MenuItem / Edit / TabItem"},
            "window": {"type": "string", "description": "可选：指定窗口标题（含片段即可），不填就是当前前台窗口"},
            "max": {"type": "integer", "description": "list 最多返回多少条，默认 40"},
        }, "required": ["pc", "action"]}}},

    {"type": "function", "function": {
        "name": "pc_mouse",
        "description": "控制鼠标。action: move(移动到x,y) / click(在x,y点一下) / double(双击) / right(右键) / scroll(在x,y滚动，amount 正数向下) / drag(从x1,y1拖到x2,y2，用 x,y 作为起点并给 x2,y2)。注意：你无法直接看到屏幕，凭坐标点界面按钮很容易点偏，点按钮请优先用 pc_ui。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "action": {"type": "string", "enum": ["move", "click", "double", "right", "scroll", "drag"]},
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "x2": {"type": "integer"}, "y2": {"type": "integer"},
            "amount": {"type": "integer", "description": "滚动格数"},
        }, "required": ["pc", "action"]}}},

    {"type": "function", "function": {
        "name": "pc_type",
        "description": "在光标位置输入一段文字（支持中文）。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC, "text": {"type": "string"},
        }, "required": ["pc", "text"]}}},

    {"type": "function", "function": {
        "name": "pc_key",
        "description": "按组合键。例如 \"enter\"、\"esc\"、\"alt+f4\"、\"ctrl+s\"、\"win+d\"、\"ctrl+shift+esc\"。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC, "keys": {"type": "string"},
        }, "required": ["pc", "keys"]}}},

    {"type": "function", "function": {
        "name": "pc_media",
        "description": "媒体与音量控制。action: play_pause / next / prev / stop / vol_up / vol_down / mute / set_volume（配 level 0-100）。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "action": {"type": "string", "enum": ["play_pause", "next", "prev", "stop",
                                                  "vol_up", "vol_down", "mute", "set_volume"]},
            "level": {"type": "integer", "description": "set_volume 时的音量 0-100"},
        }, "required": ["pc", "action"]}}},

    {"type": "function", "function": {
        "name": "pc_power",
        "description": "电源控制。action: lock(锁屏) / sleep(睡眠) / logoff(注销) / shutdown(关机) / restart(重启)。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "action": {"type": "string", "enum": ["lock", "sleep", "logoff", "shutdown", "restart"]},
        }, "required": ["pc", "action"]}}},

    {"type": "function", "function": {
        "name": "pc_windows",
        "description": "列出那台电脑上正在运行的可见窗口（标题 + 进程名），用于判断现在开着什么、要不要切过去。",
        "parameters": {"type": "object", "properties": {"pc": _PC}, "required": ["pc"]}}},

    {"type": "function", "function": {
        "name": "pc_focus",
        "description": "把那台电脑上标题包含指定文字的窗口切到前台。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC, "title": {"type": "string"},
        }, "required": ["pc", "title"]}}},

    {"type": "function", "function": {
        "name": "pc_close_window",
        "description": "关闭那台电脑上标题包含指定文字的窗口（等于点右上角关闭）。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC, "title": {"type": "string"},
        }, "required": ["pc", "title"]}}},

    {"type": "function", "function": {
        "name": "pc_clipboard",
        "description": "读写那台电脑的剪贴板。action: get / set（set 时给 text）。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC,
            "action": {"type": "string", "enum": ["get", "set"]},
            "text": {"type": "string"},
        }, "required": ["pc", "action"]}}},

    {"type": "function", "function": {
        "name": "pc_info",
        "description": "查那台电脑的负载：CPU%、内存占用、各磁盘剩余空间。",
        "parameters": {"type": "object", "properties": {"pc": _PC}, "required": ["pc"]}}},

    {"type": "function", "function": {
        "name": "pc_file_list",
        "description": "列出那台电脑某个目录下的文件。",
        "parameters": {"type": "object", "properties": {
            "pc": _PC, "path": {"type": "string", "description": "目录路径，例如 D:\\\\"},
        }, "required": ["pc", "path"]}}},

    {"type": "function", "function": {
        "name": "wake_pc",
        "description": "给关机的电脑发 Wake-on-LAN 唤醒包（需要 config.json 的 wol 里登记了 MAC）。",
        "parameters": {"type": "object", "properties": {"pc": _PC}, "required": ["pc"]}}},

    {"type": "function", "function": {
        "name": "remember_note",
        "description": "记住一条长期信息（用户偏好、常用电脑别名、常说的事），之后每轮对话都会带上。",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "要记住的一句话"},
        }, "required": ["text"]}}},
]


class Dispatcher:
    def __init__(self, hub) -> None:
        self.hub = hub
        self.on_status = None          # async callable(text) 推送过程状态

    async def _status(self, text: str) -> None:
        if self.on_status:
            try:
                await self.on_status(text)
            except Exception:
                pass

    def _targets(self, pc: str) -> list[str]:
        pc = (pc or "").strip()
        if pc.lower() in ("all", "*", "全部", "所有"):
            return list(self.hub.online_ids())
        return [self.hub.resolve(pc)] if self.hub.resolve(pc) else []

    async def run(self, name: str, args: dict) -> dict:
        try:
            return await self._run(name, args)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _run(self, name: str, args: dict) -> dict:
        if name == "list_pcs":
            return {"ok": True, "pcs": self.hub.describe()}

        if name == "remember_note":
            add_note(args.get("text", ""))
            return {"ok": True, "saved": args.get("text", "")}

        if name == "wake_pc":
            return self._wol(args.get("pc", ""))

        if name == "pc_screenshot":
            return await self._screenshot(args)

        pc_arg = args.get("pc", "")
        targets = self._targets(pc_arg)
        if not targets:
            return {"ok": False,
                    "error": f"没有叫「{pc_arg}」的在线电脑，现有：{', '.join(self.hub.online_ids()) or '（空）'}"}

        cmd_map = {
            "pc_shell": "shell", "pc_open": "open", "pc_mouse": "mouse", "pc_type": "type",
            "pc_key": "key", "pc_media": "media", "pc_power": "power", "pc_windows": "windows",
            "pc_focus": "focus", "pc_close_window": "close_window", "pc_clipboard": "clipboard",
            "pc_info": "info", "pc_file_list": "file_list", "pc_ui": "ui",
        }
        cmd = cmd_map.get(name)
        if not cmd:
            return {"ok": False, "error": f"未知工具 {name}"}

        payload = {k: v for k, v in args.items() if k != "pc"}
        label = {"shell": "执行命令", "open": "打开程序", "mouse": "操作鼠标", "type": "打字",
                 "key": "按键", "media": "媒体控制", "power": "电源操作", "windows": "查看窗口",
                 "focus": "切换窗口", "close_window": "关闭窗口", "clipboard": "剪贴板",
                 "info": "查负载", "file_list": "列目录"}.get(cmd, cmd)
        await self._status(f"{label} · {'、'.join(self.hub.display(t) for t in targets)}")

        results = await asyncio.gather(*[self.hub.call(t, cmd, payload) for t in targets])
        if len(targets) == 1:
            return {"ok": True, "pc": self.hub.display(targets[0]), **results[0]}
        return {"ok": True, "results": [
            {"pc": self.hub.display(t), **r} for t, r in zip(targets, results)]}

    # ---------- 特殊实现 ----------
    async def _screenshot(self, args: dict) -> dict:
        pid = self.hub.resolve(args.get("pc", ""))
        if not pid:
            return {"ok": False, "error": f"没有叫「{args.get('pc')}」的在线电脑"}
        await self._status(f"截屏 · {self.hub.display(pid)}")
        res = await self.hub.call(pid, "screenshot", {}, timeout=25)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "截屏失败"}
        data = res.get("data") or {}
        raw = data.get("jpeg_base64") or ""
        if not raw:
            return {"ok": False, "error": "对方没返回图像"}
        name = (args.get("save_as") or f"{pid}_{time.strftime('%Y%m%d_%H%M%S')}")
        name = "".join(c for c in name if c not in '\\/:*?"<>|') + ".jpg"
        (SHOTS / name).write_bytes(base64.b64decode(raw))
        self.hub.last_shot = {"pc": self.hub.display(pid), "file": name,
                              "jpeg": raw, "ts": time.time()}
        await self.hub.push({"type": "shot", "pc": self.hub.display(pid),
                             "file": name, "jpeg": raw, "ts": time.time()})
        return {"ok": True, "pc": self.hub.display(pid), "saved": f"shots/{name}",
                "size": data.get("size"), "note": "已保存，缩略图已推给头显"}

    def _wol(self, pc: str) -> dict:
        mac = None
        for k, v in (CFG.get("wol") or {}).items():
            if k.lower() == (pc or "").strip().lower():
                mac = v
                break
        if not mac:
            return {"ok": False, "error": f"config.json 的 wol 里没有登记「{pc}」的 MAC 地址"}
        raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
        packet = b"\xff" * 6 + raw * 16
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(packet, ("255.255.255.255", 9))
        s.close()
        return {"ok": True, "sent": mac}


def dump_tools() -> str:
    return json.dumps(TOOLS, ensure_ascii=False)
