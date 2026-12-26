# -*- coding: utf-8 -*-
"""文竹 PC（桌面窗口版）

不是网页，是一个真正的 Windows 窗口：能最大化、能缩小、能拉边框改大小。
它自己不做推理，只是把后台大脑（brain/server.py，127.0.0.1:8770）当成服务来管：
  · 看状态：大脑活着没、两台受控电脑在不在、头显接没接
  · 选模型：扫本机 / 3080Ti 上的 ollama 模型，点一下就让大脑换过去
  · 试一句话：跟头显里说话等价，用来验证"能不能操控电脑"
  · 启停：启动 / 重启 / 停止 大脑，重启本机受控端
  · 看日志：大脑最后几十行

打包：pyinstaller --onefile --noconsole --name 文竹PC
"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

APP_TITLE = "文竹 PC"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

BG = "#e8ecf1"          # 窗口底：冷调浅灰，白卡才浮得起来
CARD = "#ffffff"
LINE = "#e3e8ef"
TXT = "#141d28"
SUB = "#6b7787"
ACCENT = "#2f6bed"
ACCENT_D = "#1f55c9"
ACCENT_S = "#e7eefc"
OK = "#2f6bed"
WARN = "#d18a17"
BAD = "#dc4c4c"
DARK = "#131d2a"        # 顶部品牌卡
DARK_SOFT = "#26344a"   # 深底上的小胶囊
DARK_TXT = "#dae4f0"
DARK_SUB = "#8fa1b8"

FONT = ("Microsoft YaHei UI", 10)
FONT_S = ("Microsoft YaHei UI", 9)
FONT_B = ("Microsoft YaHei UI", 10, "bold")
FONT_T = ("Microsoft YaHei UI", 16, "bold")     # 卡片里的主数字/主模型
FONT_H = ("Microsoft YaHei UI", 10, "bold")     # 卡片标题
FONT_H2 = ("Microsoft YaHei UI", 9, "bold")     # 表头/小标题
FONT_MONO = ("Consolas", 9)


def rr(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kw):
    """在 canvas 上画一个圆角矩形（平滑多边形凑出来的）。"""
    pts = [
        x1 + r, y1, x2 - r, y1, x2 - r, y1, x2, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2 - r, x2, y2, x2, y2, x2 - r, y2, x2 - r, y2,
        x2 - r, y2, x1 + r, y2, x1 + r, y2, x1, y2, x1, y2, x1, y2 - r,
        x1, y1 + r, x1, y1 + r, x1, y1, x1, y1, x1 + r, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kw)


def capsule(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, fill: str, outline: str = ""):
    """实心胶囊：左右各一个整圆 + 中间一个矩形。半径固定为高度的一半，出来就是长圆形。"""
    h = y2 - y1
    r = h / 2
    out = fill if not outline else outline
    canvas.create_oval(x1, y1, x1 + h, y2, fill=fill, outline=out)
    canvas.create_oval(x2 - h, y1, x2, y2, fill=fill, outline=out)
    canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=fill, outline=out)


class Chip(tk.Frame):
    """深色条上的状态胶囊：一个小圆点 + 一行字。"""

    def __init__(self, parent, text: str, bg: str = DARK_SOFT, fg: str = DARK_TXT,
                 dot: str = "#7b8f87"):
        super().__init__(parent, bg=bg)
        self._bg, self._fg, self._dot, self._text = bg, fg, dot, text
        self.cv = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, height=30)
        self.cv.pack()
        self._render()

    def _render(self) -> None:
        cv = self.cv
        tmp = cv.create_text(0, 0, text=self._text, font=FONT_S, anchor="nw")
        x1, _y1, x2, _y2 = cv.bbox(tmp)
        cv.delete(tmp)
        tw = max(24, x2 - x1)
        h, pad = 30, 13
        w = pad + 7 + 9 + tw + pad
        cv.configure(width=w, height=h)
        cv.delete("all")
        capsule(cv, 0, 0, w - 1, h - 1, self._bg)
        cv.create_oval(pad - 1, h / 2 - 3.5, pad + 6, h / 2 + 3.5, fill=self._dot, outline="")
        cv.create_text(pad + 13, h / 2, text=self._text, anchor="w", font=FONT_S, fill=self._fg)

    def set(self, text: str | None = None, dot: str | None = None,
            fg: str | None = None) -> None:
        if text is not None and text != self._text:
            self._text = text
        if dot is not None:
            self._dot = dot
        if fg is not None:
            self._fg = fg
        self._render()


def _pbg(widget) -> str:
    """找一个能用的底色：ttk 控件没有 bg，就往上问一层，再不行给白的。"""
    w = widget
    for _ in range(4):
        try:
            c = w.cget("bg")
            if c:
                return str(c)
        except Exception:
            pass
        w = getattr(w, "master", None)
        if w is None:
            break
    return CARD


class PillButton(tk.Canvas):
    """四角全圆的胶囊按钮（ttk.Button 做不出圆角，只能自己画）。"""

    KINDS = {
        "Accent": {"bg": ACCENT, "fg": "#ffffff", "hover": ACCENT_D, "off": "#a9bde8"},
        "Ghost": {"bg": "#eef2f8", "fg": "#3c4a5c", "hover": "#e2e8f1", "off": "#f3f5f8"},
        "Danger": {"bg": "#fbecec", "fg": "#c53c3c", "hover": "#f7dcdc", "off": "#f7eaea"},
        "Dark": {"bg": DARK_SOFT, "fg": DARK_TXT, "hover": "#33455f", "off": "#1d2836"},
    }

    def __init__(self, parent, text: str = "", style: str = "Ghost.TButton", command=None,
                 padx: int = 18, height: int = 32, font=None, minalw: int = 0, **kw):
        kind = (style or "Ghost.TButton").split(".")[0]
        self._kind = kind if kind in self.KINDS else "Ghost"
        self._outer = kw.pop("bg", None) or _pbg(parent)
        super().__init__(parent, bg=self._outer, highlightthickness=0, bd=0,
                         width=40, height=height, **kw)
        self._text = text
        self._cmd = command
        self._padx = padx
        self._h = height
        self._font = font or FONT_S
        self._state = "normal"
        self._hover = False
        self._wmin = minalw
        self.bind("<Configure>", lambda e: self._render())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self.bind("<ButtonRelease-1>", lambda e: self._render())
        self._render()

    # ---- 外观 ----
    def _colors(self) -> dict:
        c = self.KINDS[self._kind]
        if self._state != "normal":
            return {"fill": c["off"], "fg": "#8b97a6"}
        return {"fill": c["hover"] if self._hover else c["bg"], "fg": c["fg"]}

    def _render(self) -> None:
        cv = self
        h = self._h
        tmp = cv.create_text(0, 0, text=self._text, font=self._font, anchor="nw")
        x1, _y1, x2, _y2 = cv.bbox(tmp)
        cv.delete(tmp)
        tw = max(10, x2 - x1)
        need = max(44, self._wmin, tw + self._padx * 2)
        if getattr(self, "_tw", 0) != need:
            self._tw = need
            cv.configure(width=need)
        w = max(need, cv.winfo_width())
        cv.delete("all")
        col = self._colors()
        capsule(cv, 0, 0, w - 1, h - 1, col["fill"])
        cv.create_text(w / 2, h / 2, text=self._text, font=self._font, fill=col["fg"])

    # ---- 交互 ----
    def _on_enter(self, _e=None) -> None:
        self._hover = True
        try:
            self.configure(cursor="hand2" if self._state == "normal" else "arrow")
        except Exception:
            pass
        self._render()

    def _on_leave(self, _e=None) -> None:
        self._hover = False
        self._render()

    def _on_click(self, _e=None) -> None:
        if self._state != "normal" or self._cmd is None:
            return
        self._render()
        self._cmd()

    # ---- 兼容 ttk.Button 的用法 ----
    def configure(self, **kw):  # type: ignore[override]
        if "state" in kw:
            self._state = str(kw.pop("state"))
            self._render()
        if "text" in kw and kw["text"] is not None:
            self._text = str(kw["text"])
            self._render()
        if kw:
            return super().configure(**kw)
        return None

    config = configure

    def set_kind(self, kind: str) -> None:
        self._kind = kind if kind in self.KINDS else "Ghost"
        self._render()

    def set_text(self, text: str) -> None:
        self._text = text
        self._render()


def btn(parent, text: str = "", style: str = "Ghost.TButton", command=None, **kw) -> PillButton:
    """所有按钮都走这里，出来就是胶囊形。（兼容原来 btn(...) 的写法）"""
    return PillButton(parent, text=text, style=style, command=command, **kw)


class RCard(tk.Frame):
    """圆角面板：外面一圈填 outer 色当间距，里面放内容，标题在左上。"""

    def __init__(self, parent, title: str = "", bg: str = CARD, outer: str = BG,
                 radius: int = 18, inset: int | None = None, shadow: str | None = "#d9e0e9", **kw):
        super().__init__(parent, bg=outer, **kw)
        self._bgc, self._outer, self._shadow = bg, outer, shadow
        self.R = radius
        self._inset = radius if inset is None else inset
        self.cv = tk.Canvas(self, bg=outer, highlightthickness=0, bd=0)
        self.cv.place(x=0, y=0, relwidth=1, relheight=1)
        self.inner = tk.Frame(self, bg=bg)
        self.head = None
        if title:
            fg = TXT if bg == CARD else "#e6eef9"
            self.head = tk.Frame(self.inner, bg=bg)
            self.head.pack(fill="x", padx=18, pady=(15, 6))
            tk.Label(self.head, text=title, bg=bg, fg=fg, font=FONT_H).pack(side="left")
        self.body = tk.Frame(self.inner, bg=bg)
        self.body.pack(fill="both", expand=True, padx=18, pady=(2 if title else 16, 16))
        self._body = self.body          # 老代码里用的别名
        self._head = self.head
        self.bind("<Configure>", lambda _e: self._paint())

    def _paint(self) -> None:
        w, h = self.winfo_width(), self.winfo_height()
        if w < 8 or h < 8:
            return
        r = self.R
        self.cv.delete("all")
        if self._shadow:
            rr(self.cv, 2, 4, w - 2, h, r, fill=self._shadow, outline="")  # 极轻的落影
        bottom = h - 3 if self._shadow else h - 1
        rr(self.cv, 0, 0, w - 1, bottom, r, fill=self._bgc, outline="#dfe5ee")
        i = self._inset
        self.inner.place(x=i, y=i, width=max(1, w - 2 * i), height=max(1, h - 2 * i))


# --------------------------------------------------------------------------- #
# 路径 / 配置
# --------------------------------------------------------------------------- #
def find_root() -> str:
    base = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                           else __file__))
    cur = base
    for _ in range(5):
        if os.path.isfile(os.path.join(cur, "brain", "server.py")):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return base


ROOT = find_root()
BRAIN_DIR = os.path.join(ROOT, "brain")
NODE_DIR = os.path.join(ROOT, "node")
def _runtime_python(root: str) -> str:
    """便携安装包里 python 直接在 runtime\\ 下；本机开发环境是 venv 的 runtime\\Scripts\\。"""
    for rel in (("runtime", "python.exe"), ("runtime", "Scripts", "python.exe")):
        p = os.path.join(root, *rel)
        if os.path.isfile(p):
            return p
    return os.path.join(root, "runtime", "Scripts", "python.exe")


RUNTIME_PY = _runtime_python(ROOT)
CFG_PATH = os.path.join(BRAIN_DIR, "config.json")
LOG_PATH = os.path.join(BRAIN_DIR, "log", "server.out.log")
ICON_PATH = os.path.join(ROOT, "dist", "文竹.ico")


def load_cfg() -> dict:
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


CFG = load_cfg()
SRV = CFG.get("server") or {}
PORT = int(SRV.get("port") or 8770)
TOKEN = SRV.get("token") or "wenzhu-lan-8770"


def _brain_arg() -> str:
    """--brain 192.168.31.160:8770 或环境变量 WZ_BRAIN，都优先于本地。
    另一台电脑上只放这个控制台当"看板和遥控器"，大脑留在主机器上。"""
    arg = ""
    for i, a in enumerate(sys.argv):
        if a == "--brain" and i + 1 < len(sys.argv):
            arg = sys.argv[i + 1]
        elif a.startswith("--brain="):
            arg = a.split("=", 1)[1]
    arg = (arg or os.environ.get("WZ_BRAIN") or "").strip()
    if arg and "://" not in arg:
        arg = "http://" + arg
    return arg.rstrip("/")


BASE = _brain_arg() or f"http://127.0.0.1:{PORT}"
REMOTE = not BASE.startswith(("http://127.0.0.1", "http://localhost"))


def asr_is_path(s: str) -> bool:
    """用户选的模型是不是一个硬盘路径（而不是 small / 0.6B 这种档位名）。"""
    s = (s or "").strip()
    return len(s) > 2 and ("\\" in s or "/" in s)


def http_json(path: str, body: dict | None = None, timeout: float = 20.0) -> dict:
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # 服务端的 400 会带一段 {"ok":false,"error":"探不通，没保存：…"}，
        # urllib 默认把它吞成 "HTTP Error 400"，这里把正文取出来交给界面显示。
        raw = exc.read().decode("utf-8", "replace")
        try:
            obj = json.loads(raw)
        except Exception:  # noqa: BLE001
            obj = None
        if isinstance(obj, dict):
            obj.setdefault("ok", False)
            obj.setdefault("error", f"HTTP {exc.code}: {raw[:300]}")
            return obj
        return {"ok": False, "error": f"HTTP {exc.code}: {raw[:300]}"}


def http_bytes(path: str, body: dict | None = None, timeout: float = 120.0) -> bytes:
    """要拿音频流（试听）时用：只回原始字节，不当 JSON 解。"""
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def port_open(host: str = "127.0.0.1", port: int = PORT, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def ps(cmd: str, timeout: float = 30.0) -> str:
    """跑一条 PowerShell（用来找/杀后台进程）。"""
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, text=True, timeout=timeout,
                       creationflags=CREATE_NO_WINDOW)
    return (p.stdout or "") + (p.stderr or "")


def read_log_tail(path: str, n: int = 200) -> list[str]:
    """读日志最后 n 行。

    同一个日志文件里可能新老两种编码混着（老版本后台用 GBK 写，新版是 UTF-8），整体按
    一种编码解就会满屏"����"。这里一行一行试：UTF-8 → GBK → 替换符兜底。
    """
    with open(path, "rb") as f:
        raw = f.read()
    if not raw:
        return []
    chunk = raw[-262144:]
    if len(raw) > len(chunk):
        cut = chunk.find(b"\n")
        chunk = chunk[cut + 1:] if cut >= 0 else chunk   # 尾部截断可能切半行
    out: list[str] = []
    for line in chunk.splitlines(keepends=True):
        for enc in ("utf-8", "gbk"):
            try:
                out.append(line.decode(enc))
                break
            except UnicodeDecodeError:
                continue
        else:
            out.append(line.decode("utf-8", errors="replace"))
    return out[-n:]


def utf8_env() -> dict:
    """给子进程加 UTF-8 环境：不然 Windows 下 Python 默认按 GBK 写日志，读出来就是乱码。"""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# --------------------------------------------------------------------------- #
def main() -> None:
    if os.name == "nt":
        try:
            import ctypes
            # 按显示器 DPI 感知：150% 缩放下字才不会糊、窗口尺寸才按真实像素算
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

    App().run()


class App:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(APP_TITLE if not REMOTE else
                        f"{APP_TITLE} · 连 {BASE.replace('http://', '')}")
        self.root.configure(bg=BG)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w = max(1000, min(1300, sw - 90))
        h = max(640, min(900, sh - 110))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 4)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(980, 620)
        self.root.resizable(True, True)
        # 只在打开这一下浮到最上层让你看见，2.5 秒后自动落回普通层，
        # 免得一直压着后面要打开的浏览器/记事本（要常驻置顶就勾顶部「置顶」）
        try:
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.after(2500, self._settle_top)
        except Exception:
            pass
        if os.path.isfile(ICON_PATH):
            try:
                self.root.iconbitmap(ICON_PATH)
            except Exception:
                pass

        self.q: queue.Queue = queue.Queue()
        self.brain_up = False
        self.state: dict = {}
        self.llm_info: dict = {}
        self.presets: dict = {}
        self.model_map: dict[str, tuple[str, str]] = {}
        self.busy = False
        self.spawned_pid: int | None = None
        self.pin_var = tk.BooleanVar(value=False)     # 默认不常驻置顶

        self._style()
        self.asr_py = ""
        self._build()
        self._pump()
        self.root.after(200, self.refresh_state)
        self.root.after(600, self.scan_models)
        self.root.after(700, self.load_llm_info)
        self.root.after(760, self.load_asr_info)
        if os.environ.get("WZ_DIALOG"):                 # 截图/自测用：直接把自定义对话框弹出来
            self.root.after(2600, lambda: self.custom_asr(os.environ.get("WZ_DIALOG") or "whisper"))
        self.root.after(900, self.tail_log)
        self.root.after(1500, self._tick)
        self.root.after(1200, self._autostart)

    def _autostart(self) -> None:
        """双击打开控制台时，后台没跑就自己把它拉起来。"""
        if not port_open():
            self.bg(self.start_brain)

    # ---------------------------- 外观 ---------------------------------- #
    def _style(self) -> None:
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", font=FONT, background=BG, foreground=TXT)
        st.configure("TFrame", background=BG, borderwidth=0)
        st.configure("Card.TFrame", background=CARD, relief="flat", borderwidth=0)
        st.configure("TLabel", background=BG, foreground=TXT, borderwidth=0)
        st.configure("Card.TLabel", background=CARD, foreground=TXT)
        st.configure("Sub.Card.TLabel", background=CARD, foreground=SUB, font=FONT_S)
        st.configure("H.Card.TLabel", background=CARD, foreground=SUB, font=FONT_S)
        st.configure("Title.TLabel", background=CARD, foreground=TXT, font=FONT_T)
        st.configure("H.TLabel", background=CARD, foreground=TXT, font=FONT_H)

        # 按钮：直角棱角全部去掉，主操作实心竹青，次要浅灰底，停止用淡红
        st.configure("TButton", padding=(13, 7), font=FONT_S, borderwidth=0,
                     background="#eef1f6", foreground="#3a4757", relief="flat", focusthickness=0)
        st.map("TButton", background=[("active", "#e4e9f1"), ("pressed", "#dbe1ea")])
        st.configure("Accent.TButton", padding=(18, 9), font=FONT_B, borderwidth=0,
                     background=ACCENT, foreground="#ffffff", relief="flat", focusthickness=0)
        st.map("Accent.TButton",
               background=[("active", ACCENT_D), ("pressed", ACCENT_D), ("disabled", "#a8c1b8")],
               foreground=[("disabled", "#f2f7f4")])
        st.configure("Ghost.TButton", padding=(13, 7), font=FONT_S, borderwidth=0,
                     background="#eff2f7", foreground="#3a4757", relief="flat", focusthickness=0)
        st.map("Ghost.TButton", background=[("active", "#e4e9f1"), ("pressed", "#dbe1ea")])
        st.configure("Danger.TButton", padding=(13, 7), font=FONT_S, borderwidth=0,
                     background="#fbeceb", foreground="#c53c3c", relief="flat", focusthickness=0)
        st.map("Danger.TButton", background=[("active", "#f7dedc")])
        st.configure("Dark.TButton", padding=(14, 7), font=FONT_S, borderwidth=0,
                     background=DARK_SOFT, foreground=DARK_TXT, relief="flat", focusthickness=0)
        st.map("Dark.TButton", background=[("active", "#33455f")])

        # 输入框：细边、内白、无立体感
        for name in ("TEntry",):
            st.configure(name, padding=8, fieldbackground="#f8fafc", foreground=TXT,
                         bordercolor=LINE, lightcolor=LINE, darkcolor=LINE, insertcolor=TXT,
                         borderwidth=1, relief="flat")
        st.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)],
               darkcolor=[("focus", ACCENT)])
        st.configure("TCombobox", padding=7, fieldbackground="#f8fafc", foreground=TXT,
                     background="#eff2ed", bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                     arrowcolor=SUB, borderwidth=1, relief="flat")
        st.map("TCombobox", fieldbackground=[("readonly", "#f8fafc")],
               bordercolor=[("focus", ACCENT)], arrowcolor=[("active", ACCENT)])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_S)
        self.root.option_add("*TCombobox*Listbox.selectForeground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.font", FONT_S)

        # 标签页：整块无边框，选中页浅绿底 + 竹青字
        st.configure("TNotebook", background=CARD, borderwidth=0, tabmargins=(0, 2, 0, 8))
        st.configure("TNotebook.Tab", padding=(16, 8), font=FONT_S, borderwidth=0,
                     background="#f1f4f9", foreground=SUB,
                     lightcolor="#f1f4f9", darkcolor="#f1f4f9", bordercolor="#f1f4f9",
                     relief="flat", focusthickness=0)
        st.map("TNotebook.Tab",
               background=[("selected", "#dbe6fb"), ("active", "#e8eef7")],
               foreground=[("selected", ACCENT), ("active", "#43504a")],
               lightcolor=[("selected", "#dbe6fb")], darkcolor=[("selected", "#dbe6fb")],
               bordercolor=[("selected", "#dbe6fb")],
               expand=[("selected", (0, 0, 0, 0))])
        try:
            st.layout("TNotebook", [("TNotebook.client", {"sticky": "nswe"})])
        except Exception:
            pass

        st.configure("TRadiobutton", background=CARD, foreground=TXT, font=FONT_S,
                     focusthickness=0, borderwidth=0)
        st.map("TRadiobutton", background=[("active", CARD)],
               indicatorcolor=[("selected", ACCENT), ("!selected", "#cdd6cf")])

        # 表格：去掉网格感，行高放松，表头变浅灰小字
        st.configure("Treeview", background=CARD, fieldbackground=CARD, foreground="#2a3546",
                     rowheight=32, font=FONT_S, borderwidth=0, relief="flat")
        st.configure("Treeview.Heading", font=FONT_H2, background=CARD, foreground=SUB,
                     relief="flat", borderwidth=0, padding=(6, 8))
        st.map("Treeview.Heading", background=[("active", CARD)])
        st.map("Treeview", background=[("selected", ACCENT_S)], foreground=[("selected", "#12203a")])
        try:
            st.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        except Exception:
            pass

        st.configure("Vertical.TScrollbar", background="#e5eaf1", troughcolor=BG, borderwidth=0,
                     arrowsize=0, relief="flat", width=8)
        st.map("Vertical.TScrollbar", background=[("active", "#d4dbe4")])
        st.configure("Dark.Vertical.TScrollbar", background="#2c3c52", troughcolor="#121b26",
                     borderwidth=0, arrowsize=0, relief="flat", width=8)
        st.map("Dark.Vertical.TScrollbar", background=[("active", "#3b4f6a")])

    def _card(self, parent, title: str) -> RCard:
        outer = RCard(parent, title)
        return outer

    # ---------------------------- 界面 ---------------------------------- #
    def _build(self) -> None:
        # 顶部：一整块四角全圆的深色品牌卡（不再是通栏长方条）
        hero_holder = tk.Frame(self.root, bg=BG, height=112)
        hero_holder.pack(fill="x", side="top", padx=14, pady=(14, 0))
        hero_holder.pack_propagate(False)
        hero = RCard(hero_holder, bg=DARK, outer=BG, radius=24, inset=10, shadow="#ccd5e2")
        hero.pack(fill="both", expand=True)
        hero.body.pack_configure(padx=18, pady=10)

        left = tk.Frame(hero.body, bg=DARK)
        left.pack(side="left")
        logo = tk.Canvas(left, width=40, height=40, bg=DARK, highlightthickness=0, bd=0)
        logo.pack(side="left", padx=(0, 12))
        rr(logo, 1, 1, 38, 38, 13, fill=ACCENT, outline="")
        logo.create_text(19.5, 20, text="文", fill="#ffffff", font=("Microsoft YaHei UI", 15, "bold"))
        tk.Label(left, text=APP_TITLE, bg=DARK, fg="#ffffff",
                 font=("Microsoft YaHei UI", 16, "bold")).pack(side="left")
        tk.Label(left, text="局域网电脑管家 · 控制台", bg=DARK, fg=DARK_SUB, font=FONT_S
                 ).pack(side="left", padx=(10, 0), pady=(5, 0))

        right = tk.Frame(hero.body, bg=DARK)
        right.pack(side="right")
        btn(right, text="网页版", style="Dark.TButton",
                   command=self.open_web).pack(side="right")
        self.pin_var_ui = tk.Checkbutton(right, text="置顶", variable=self.pin_var, command=self._toggle_pin,
                       bg=DARK, fg=DARK_SUB, selectcolor=DARK, activebackground=DARK,
                       activeforeground="#ffffff", bd=0, highlightthickness=0,
                       font=FONT_S, cursor="hand2")
        self.pin_var_ui.pack(side="right", padx=(0, 10), pady=(1, 0))

        # 状态胶囊
        lights = tk.Frame(hero.body, bg=DARK)
        lights.pack(side="right", padx=(0, 10))
        self.dot_brain = self._light(lights, "大脑 · 连接中")
        self.dot_nodes = self._light(lights, "受控电脑 0/0")
        self.dot_head = self._light(lights, "头显 未接入")

        # 主体（先让底部按钮和日志占住底边，中间那块吃剩下的空间）
        self._build_footer()
        self._build_log()

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(12, 4))
        body.columnconfigure(0, weight=56)
        body.columnconfigure(1, weight=44)
        body.rowconfigure(0, weight=1)

        leftc = tk.Frame(body, bg=BG)
        leftc.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        leftc.rowconfigure(0, weight=1)
        leftc.columnconfigure(0, weight=1)

        rightc = tk.Frame(body, bg=BG)
        rightc.grid(row=0, column=1, sticky="nsew")
        rightc.rowconfigure(0, weight=1)
        rightc.rowconfigure(1, weight=0, minsize=184)
        rightc.columnconfigure(0, weight=1)

        self._build_model(leftc)
        self._build_pcs(rightc)
        self._build_chat(rightc)

        self.set_hint("正在连后台…")

    def _light(self, parent, name: str) -> Chip:
        chip = Chip(parent, name, bg=DARK_SOFT, fg=DARK_TXT, dot="#7b8f87")
        chip.pack(side="left", padx=(0, 8))
        return chip

    def _light_set(self, light: Chip, on: bool, text: str | None = None, warn: bool = False) -> None:
        color = BAD if (not on and not warn) else (WARN if warn else OK)
        light.set(text=text, dot=color)

    def _build_model(self, parent) -> None:
        card = self._card(parent, "大脑模型 · 语音识别")
        card.grid(row=0, column=0, sticky="nsew")
        b = card._body  # type: ignore[attr-defined]

        self.lbl_cur = ttk.Label(b, text="当前：—", style="Card.TLabel", font=FONT_T)
        self.lbl_cur.pack(anchor="w")
        self.lbl_cur_sub = ttk.Label(b, text="", style="Sub.Card.TLabel")
        self.lbl_cur_sub.pack(anchor="w", pady=(4, 12))

        # 自定义分段标签（三个胶囊），不用 ttk.Notebook：那个方框和胶囊按钮不搭
        tabs = tk.Frame(b, bg=CARD)
        tabs.pack(fill="x", pady=(0, 10))
        self.tab_btns: dict[str, PillButton] = {}
        for key, label in (("local", "本机 / 3080Ti"), ("cloud", "云端 / 自定义 OpenAI"),
                           ("asr", "语音识别"), ("tts", "语音合成 · 声音")):
            p = btn(tabs, label, style="Ghost.TButton", padx=12, height=30,
                    command=lambda k=key: self._select_tab(k))
            p.pack(side="left", padx=(0, 6))
            self.tab_btns[key] = p

        holder = tk.Frame(b, bg=CARD)
        holder.pack(fill="x")
        self.tab_bodies: dict[str, tk.Frame] = {}
        self._tab_now = ""

        # ---- 本地（ollama） ----
        tab1 = tk.Frame(holder, bg=CARD)
        self.tab_bodies["local"] = tab1

        self.cmb = ttk.Combobox(tab1, values=[], state="readonly", font=FONT_S)
        self.cmb.pack(fill="x", pady=(8, 0))

        r1 = ttk.Frame(tab1, style="Card.TFrame")
        r1.pack(fill="x", pady=(8, 0))
        btn(r1, text="应用", style="Accent.TButton",
                   command=self.apply_local).pack(side="right")
        btn(r1, text="测一下", style="Ghost.TButton",
                   command=self.test_local).pack(side="right", padx=(0, 6))
        btn(r1, text="刷新列表", style="Ghost.TButton",
                   command=self.scan_models).pack(side="right", padx=(0, 6))

        self.lbl_model_hint = ttk.Label(tab1, text="", style="Sub.Card.TLabel",
                                        wraplength=520, justify="left")
        self.lbl_model_hint.pack(anchor="w", pady=(8, 0))
        tab1.bind("<Configure>",
                  lambda e: self.lbl_model_hint.configure(wraplength=max(220, e.width - 10)))

        # ---- 云端 / 自定义 ----
        tab2 = tk.Frame(holder, bg=CARD)
        self.tab_bodies["cloud"] = tab2
        tab2.columnconfigure(1, weight=1)

        ttk.Label(tab2, text="服务商", style="Sub.Card.TLabel").grid(
            row=0, column=0, sticky="w", pady=(10, 4), padx=(0, 8))
        self.cmb_cloud = ttk.Combobox(tab2, values=[], state="readonly", font=FONT_S)
        self.cmb_cloud.grid(row=0, column=1, columnspan=2, sticky="ew", pady=(10, 4))
        self.cmb_cloud.bind("<<ComboboxSelected>>", self._on_preset)

        ttk.Label(tab2, text="接口地址", style="Sub.Card.TLabel").grid(
            row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        self.ent_base = ttk.Entry(tab2, font=FONT_S)
        self.ent_base.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)

        ttk.Label(tab2, text="模型名", style="Sub.Card.TLabel").grid(
            row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        self.ent_model = ttk.Entry(tab2, font=FONT_S)
        self.ent_model.grid(row=2, column=1, columnspan=2, sticky="ew", pady=4)

        ttk.Label(tab2, text="API Key", style="Sub.Card.TLabel").grid(
            row=3, column=0, sticky="w", pady=4, padx=(0, 8))
        self.ent_key = ttk.Entry(tab2, font=FONT_S, show="•")
        self.ent_key.grid(row=3, column=1, sticky="ew", pady=4)

        r2 = ttk.Frame(tab2, style="Card.TFrame")
        r2.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        btn(r2, text="应用", style="Accent.TButton",
                   command=self.apply_cloud).pack(side="right")
        btn(r2, text="测一下", style="Ghost.TButton",
                   command=self.test_cloud).pack(side="right", padx=(0, 6))
        btn(r2, text="清空 Key", style="Ghost.TButton",
                   command=self.clear_key).pack(side="right", padx=(0, 6))

        self.lbl_cloud_hint = ttk.Label(tab2, text="", style="Sub.Card.TLabel",
                                        wraplength=520, justify="left")
        self.lbl_cloud_hint.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 2))
        tab2.bind("<Configure>",
                  lambda e: self.lbl_cloud_hint.configure(wraplength=max(220, e.width - 170)))

        # ---- 语音识别（听谁的耳朵） ----
        tab3 = tk.Frame(holder, bg=CARD)
        self.tab_bodies["asr"] = tab3
        self._asr_mode = "local"

        top = tk.Frame(tab3, bg=CARD)
        top.pack(fill="x", pady=(10, 8))
        tk.Label(top, text="头显说的话交给谁认字", bg=CARD, fg=SUB,
                 font=FONT_S).pack(side="left")
        self.btn_md_cloud = btn(top, "云端接口", style="Ghost.TButton", padx=14, height=28,
                                command=lambda: self._set_asr_mode("cloud"))
        self.btn_md_cloud.pack(side="right")
        self.btn_md_local = btn(top, "本机模型", style="Accent.TButton", padx=14, height=28,
                                command=lambda: self._set_asr_mode("local"))
        self.btn_md_local.pack(side="right", padx=(0, 6))

        # 本机模型
        self.frm_asr_local = tk.Frame(tab3, bg=CARD)
        self.frm_asr_local.pack(fill="x")
        self.cmb_asr = ttk.Combobox(self.frm_asr_local, values=[], state="readonly", font=FONT_S)
        self.cmb_asr.pack(fill="x")
        r3 = tk.Frame(self.frm_asr_local, bg=CARD)
        r3.pack(fill="x", pady=(8, 0))
        btn(r3, text="应用", style="Accent.TButton", command=self.apply_asr).pack(side="right")
        btn(r3, text="选文件夹…", style="Ghost.TButton",
            command=self.custom_asr).pack(side="right", padx=(0, 6))
        btn(r3, text="扫一遍本机", style="Ghost.TButton",
            command=self.scan_asr_models).pack(side="right", padx=(0, 6))
        self.lbl_asr_hint = tk.Label(self.frm_asr_local, text="", bg=CARD, fg=SUB, font=FONT_S,
                                     wraplength=520, justify="left")
        self.lbl_asr_hint.pack(anchor="w", pady=(8, 0))
        self.frm_asr_local.bind(
            "<Configure>", lambda e: self.lbl_asr_hint.configure(wraplength=max(220, e.width - 10)))

        # 云端接口（电脑弱的用户走这条）
        self.frm_asr_cloud = tk.Frame(tab3, bg=CARD)
        self.frm_asr_cloud.columnconfigure(1, weight=1)
        tk.Label(self.frm_asr_cloud, text="服务商", bg=CARD, fg=SUB, font=FONT_S).grid(
            row=0, column=0, sticky="w", pady=3, padx=(0, 8))
        self.cmb_asr_cloud = ttk.Combobox(self.frm_asr_cloud, values=[], state="readonly", font=FONT_S)
        self.cmb_asr_cloud.grid(row=0, column=1, columnspan=2, sticky="ew", pady=3)
        self.cmb_asr_cloud.bind("<<ComboboxSelected>>", self._on_asr_preset)

        tk.Label(self.frm_asr_cloud, text="接口地址", bg=CARD, fg=SUB, font=FONT_S).grid(
            row=1, column=0, sticky="w", pady=3, padx=(0, 8))
        self.ent_ac_base = ttk.Entry(self.frm_asr_cloud, font=FONT_S)
        self.ent_ac_base.grid(row=1, column=1, columnspan=2, sticky="ew", pady=3)

        tk.Label(self.frm_asr_cloud, text="模型名", bg=CARD, fg=SUB, font=FONT_S).grid(
            row=2, column=0, sticky="w", pady=3, padx=(0, 8))
        mid = tk.Frame(self.frm_asr_cloud, bg=CARD)
        mid.grid(row=2, column=1, columnspan=2, sticky="ew", pady=3)
        mid.columnconfigure(0, weight=1)
        mid.columnconfigure(2, weight=1)
        self.ent_ac_model = ttk.Entry(mid, font=FONT_S, width=18)
        self.ent_ac_model.grid(row=0, column=0, sticky="ew")
        tk.Label(mid, text="Key", bg=CARD, fg=SUB, font=FONT_S).grid(row=0, column=1, padx=8)
        self.ent_ac_key = ttk.Entry(mid, font=FONT_S, show="•", width=16)
        self.ent_ac_key.grid(row=0, column=2, sticky="ew")

        r3c = tk.Frame(self.frm_asr_cloud, bg=CARD)
        r3c.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.lbl_asr_cloud_hint = tk.Label(r3c, text="电脑弱就走云端：选服务商、贴 Key，点「应用」。",
                                          bg=CARD, fg=SUB,
                                          font=FONT_S, wraplength=300, justify="left")
        self.lbl_asr_cloud_hint.pack(side="left", fill="x", expand=True, pady=(4, 0))
        btn(r3c, text="应用", style="Accent.TButton",
            command=self.apply_asr_cloud).pack(side="right")
        btn(r3c, text="测一下", style="Ghost.TButton",
            command=self.test_asr_cloud).pack(side="right", padx=(0, 6))
        r3c.bind("<Configure>",
                 lambda e: self.lbl_asr_cloud_hint.configure(wraplength=max(140, e.width - 190)))
        self.asr_map: dict[str, tuple[str, str]] = {}
        self.asr_found: list[dict] = []
        self.asr_cloud_presets: dict[str, dict] = {}

        # ---- 语音合成（念白用谁的声音） ----
        tab4 = tk.Frame(holder, bg=CARD)
        self.tab_bodies["tts"] = tab4
        self.tts_info: dict = {}

        self.lbl_tts_state = tk.Label(tab4, text="当前念白：—", bg=CARD, fg=TXT, font=FONT_S,
                                      wraplength=520, justify="left")
        self.lbl_tts_state.pack(anchor="w", pady=(8, 4))

        f1 = tk.Frame(tab4, bg=CARD)
        f1.pack(fill="x", pady=(2, 2))
        tk.Label(f1, text="服务地址", bg=CARD, fg=SUB, font=FONT_S).pack(side="left")
        self.ent_tts_base = ttk.Entry(f1, font=FONT_S)
        self.ent_tts_base.pack(side="left", fill="x", expand=True, padx=(8, 0))

        f2 = tk.Frame(tab4, bg=CARD)
        f2.pack(fill="x", pady=(3, 2))
        tk.Label(f2, text="它的目录", bg=CARD, fg=SUB, font=FONT_S).pack(side="left")
        self.ent_tts_dir = ttk.Entry(f2, font=FONT_S)
        self.ent_tts_dir.pack(side="left", fill="x", expand=True, padx=(8, 0))

        # 注意：先 pack 右边的按钮，再 pack 会 expand 的标签，否则标签把按钮挤掉、两个叠在一起
        f3 = tk.Frame(tab4, bg=CARD)
        f3.pack(fill="x", pady=(7, 0))
        btn(f3, text="应用", style="Accent.TButton",
            command=self.apply_tts).pack(side="right")
        btn(f3, text="试听", style="Ghost.TButton",
            command=self.tts_preview).pack(side="right", padx=(0, 6))
        btn(f3, text="启动服务", style="Ghost.TButton",
            command=self.tts_start).pack(side="right", padx=(0, 6))
        btn(f3, text="选文件夹…", style="Ghost.TButton",
            command=self._pick_tts_dir).pack(side="left", padx=(6, 0))
        btn(f3, text="自动检测", style="Ghost.TButton",
            command=self.tts_detect).pack(side="left")

        f4 = tk.Frame(tab4, bg=CARD)
        f4.pack(fill="x", pady=(5, 0))
        # 念白只用她自己的声音，这里不再放「换成系统女声」的开关
        self.lbl_tts_hint = tk.Label(f4, text="", bg=CARD, fg=SUB, font=FONT_S,
                                     wraplength=330, justify="left")
        self.lbl_tts_hint.pack(side="left", fill="x", expand=True, padx=(0, 8))
        tab4.bind("<Configure>", lambda e: self.lbl_tts_hint.configure(
            wraplength=max(140, e.width - 190)))

        self._select_tab("local")
        if os.environ.get("WZ_ASR_MODE") == "cloud":     # 只给截图/自测用
            self._set_asr_mode("cloud")
        if os.environ.get("WZ_TAB") == "tts":
            self._select_tab("tts")

    def _build_quick(self, parent) -> None:
        card = self._card(parent, "快捷试一下（点一下就等于对它说话）")
        card.grid(row=1, column=0, sticky="new", pady=(12, 0))
        b = card._body  # type: ignore[attr-defined]
        items = [
            ("让它打开记事本", "打开记事本"),
            ("让它截个屏", "截个屏"),
        ]
        for label, cmd in items:
            btn(b, text=label, style="Ghost.TButton",
                       command=lambda c=cmd: self.quick(c)).pack(fill="x", pady=3)

    def quick(self, text: str) -> None:
        if not self.brain_up:
            self.set_hint("后台没在跑，先点「启动大脑」", BAD)
            return
        self.ent.delete(0, "end")
        self.ent.insert(0, text)
        self.send_chat()

    def _build_pcs(self, parent) -> None:
        card = self._card(parent, "受控电脑（这两台才听它的话）")
        card.grid(row=1, column=0, sticky="nsew", pady=(12, 0))
        b = card._body  # type: ignore[attr-defined]

        cols = ("name", "ip", "state", "win")
        self.tree = ttk.Treeview(b, columns=cols, show="headings", height=3)
        for c, t, w, anc in (("name", "电脑", 128, "w"), ("ip", "IP", 150, "w"),
                             ("state", "状态", 56, "center"), ("win", "前台窗口", 230, "w")):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor=anc, stretch=(c == "win"))
        vs = ttk.Scrollbar(b, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")

    def _build_chat(self, parent) -> None:
        card = self._card(parent, "试一句话（等于对着头显说话）")
        card.grid(row=0, column=0, sticky="nsew")
        b = card._body  # type: ignore[attr-defined]

        panel = RCard(b, bg="#f4f8fd", outer=CARD, radius=12, shadow=None)
        panel.pack(fill="both", expand=True)
        panel.body.pack_configure(padx=14, pady=12)
        self.chat_out = tk.Text(panel.body, bg="#f4f8fd", fg="#22303f", font=FONT_S, wrap="word",
                                relief="flat", highlightthickness=0, bd=0,
                                padx=0, pady=0, height=14, width=30,
                                spacing1=3, spacing3=6,
                                insertbackground=TXT, selectbackground=ACCENT_S)
        self.chat_out.tag_configure("who", foreground=ACCENT, font=FONT_H2)
        self.chat_out.tag_configure("me", foreground="#93a0af", font=FONT_H2)
        cs = ttk.Scrollbar(panel.body, orient="vertical", command=self.chat_out.yview)
        self.chat_out.configure(yscrollcommand=cs.set, state="disabled")
        self.chat_out.pack(side="left", fill="both", expand=True)
        cs.pack(side="right", fill="y", padx=(8, 0))

        row = tk.Frame(b, bg=CARD)
        row.pack(fill="x", pady=(12, 0))
        self.ent = ttk.Entry(row, font=FONT)
        self.ent.pack(side="left", fill="x", expand=True, ipady=3)
        self.ent.bind("<Return>", lambda e: self.send_chat())
        self.btn_send = btn(row, text="发送", style="Accent.TButton", command=self.send_chat)
        self.btn_send.pack(side="left", padx=(10, 0))

        self._chat_line("系统", "试试「打开记事本」「截个屏」「把 3080Ti 上的微信打开」。")

    def _build_log(self) -> None:
        holder = tk.Frame(self.root, bg=BG, height=232)
        holder.pack(fill="x", side="bottom", padx=16, pady=(0, 8))
        holder.pack_propagate(False)

        card = self._card(holder, "大脑日志")
        card.pack(fill="both", expand=True)
        b = card._body  # type: ignore[attr-defined]
        panel = RCard(b, bg="#121b26", outer=CARD, radius=12, shadow=None)
        panel.pack(fill="both", expand=True)
        panel.body.pack_configure(padx=12, pady=10)
        self.log_txt = tk.Text(panel.body, bg="#121b26", fg="#c3d1e0", font=FONT_MONO,
                               wrap="none", relief="flat", highlightthickness=0, bd=0,
                               height=3, padx=0, pady=4, spacing1=1, spacing3=1,
                               insertbackground="#c3d1e0", selectbackground="#31507a")
        ls = ttk.Scrollbar(panel.body, orient="vertical", style="Dark.Vertical.TScrollbar",
                           command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=ls.set, state="disabled")
        self.log_txt.pack(side="left", fill="x")
        ls.pack(side="right", fill="y", padx=(8, 0))

    def _build_footer(self) -> None:
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", side="bottom", padx=16, pady=(2, 12))
        btn(bar, text="启动大脑", style="Accent.TButton",
                   command=lambda: self.bg(self.start_brain)).pack(side="left")
        btn(bar, text="重启", style="Ghost.TButton",
                   command=lambda: self.bg(self.restart_brain)).pack(side="left", padx=(8, 0))
        btn(bar, text="停止", style="Danger.TButton",
                   command=lambda: self.bg(self.stop_brain)).pack(side="left", padx=(6, 0))
        btn(bar, text="重启本机受控端", style="Ghost.TButton",
                   command=lambda: self.bg(self.restart_node)).pack(side="left", padx=(16, 0))

        self.lbl_status = tk.Label(bar, text="", bg=BG, fg=SUB, font=FONT_S, anchor="e")
        self.lbl_status.pack(side="right")

    # -------------------------- 线程 / 队列 ----------------------------- #
    def bg(self, fn, *a) -> None:
        def run():
            try:
                fn(*a)
            except Exception as exc:  # noqa: BLE001
                msg = f"{type(exc).__name__}: {exc}"
                self.post(lambda: self.set_hint(msg, WARN))
        threading.Thread(target=run, daemon=True).start()

    def post(self, fn) -> None:
        self.q.put(fn)

    def _pump(self) -> None:
        while True:
            try:
                fn = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        self.root.after(80, self._pump)

    def _tick(self) -> None:
        self.refresh_state()
        self.root.after(3000, self._tick)

    # ---------------------------- 状态 ---------------------------------- #
    def set_hint(self, text: str, color: str = SUB) -> None:
        self.lbl_status.configure(text=text, fg=color)

    def _chat_line(self, who: str, text: str) -> None:
        tag = "who" if who in ("系统", "文竹") else "me"
        self.chat_out.configure(state="normal")
        self.chat_out.insert("end", f"{who}", tag)
        self.chat_out.insert("end", f"　{text}\n")
        rows = int(self.chat_out.index("end-1c").split(".")[0])
        if rows <= 13:
            self.chat_out.yview_moveto(0)
            self.chat_out.after(40, lambda: self.chat_out.yview_moveto(0))
        else:
            self.chat_out.see("end")
        self.chat_out.configure(state="disabled")

    def refresh_state(self) -> None:
        def job():
            try:
                st = http_json("/api/state", timeout=3)
            except Exception:
                self.post(lambda: self._state_fail())
                return
            try:
                info = http_json("/api/llm", timeout=3)
            except Exception:
                info = None
            self.post(lambda: self._state_ok(st))
            if info:
                self.post(lambda: self._llm_info_ok(info))
        threading.Thread(target=job, daemon=True).start()

    def _state_fail(self) -> None:
        self.brain_up = False
        self.state = {}
        self._light_set(self.dot_brain, False, "大脑 关")
        self._light_set(self.dot_nodes, False, "受控电脑 0", warn=True)
        self.lbl_cur.configure(text="当前：—")
        self.lbl_cur_sub.configure(text="后台没在跑，点左下角「启动大脑」")
        for i in self.tree.get_children():
            self.tree.delete(i)

    def _state_ok(self, st: dict) -> None:
        self.brain_up = True
        self.state = st
        up = int(st.get("uptime") or 0)
        h, m = up // 3600, (up % 3600) // 60
        self._light_set(self.dot_brain, True, f"大脑 已跑 {h}h{m:02d}m")

        pcs = st.get("pcs") or []
        online = [p for p in pcs if p.get("online")]
        self._light_set(self.dot_nodes, bool(online), f"受控电脑 {len(online)}/{len(pcs)}")

        self.lbl_cur.configure(text=f"当前：{st.get('model') or '—'}")
        cur = (self.llm_info or {}).get("current") or {}
        if (cur.get("provider") or "ollama") == "openai":
            self.lbl_cur.configure(text=f"当前：{cur.get('model') or st.get('model')}（云端）")
            self.lbl_cur_sub.configure(
                text=f"{cur.get('base_url') or ''}   key {cur.get('key_hint') or '未填写'}")
        elif cur.get("base_url"):
            self.lbl_cur_sub.configure(text=cur.get("base_url"))

        if st.get("asr"):
            self._asr_label(st["asr"])

        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for p in pcs:
            wins = p.get("windows") or []
            self.tree.insert("", "end", values=(p.get("name") or p.get("host"),
                                                p.get("ip") or "",
                                                "在线" if p.get("online") else "离线",
                                                wins[0] if wins else "—"))
        if sel:
            for iid in self.tree.get_children():
                if self.tree.item(iid, "values")[0] in [self.tree.item(s, "values")[0] for s in sel]:
                    self.tree.selection_add(iid)

    def tail_log(self) -> None:
        def job():
            lines: list[str] = []
            try:
                lines = read_log_tail(LOG_PATH, 200)
            except Exception:
                pass
            head = any("[headset] 接入" in ln for ln in lines[-60:])
            self.post(lambda: self._log_ok(lines, head))
        threading.Thread(target=job, daemon=True).start()
        self.root.after(2500, self.tail_log)

    def _log_ok(self, lines: list[str], head_ok: bool) -> None:
        self._light_set(self.dot_head, head_ok, "头显 已接入" if head_ok else "头显 —",
                        warn=not head_ok)
        txt = "".join(lines).rstrip()
        if txt:
            self.log_txt.configure(state="normal")
            self.log_txt.delete("1.0", "end")
            self.log_txt.insert("end", txt)
            self.log_txt.see("end")
            self.log_txt.yview(self.log_txt.index("@0,0"))   # 顶到整行，别露出半行字
            self.log_txt.configure(state="disabled")

    # ---------------------------- 模型 ---------------------------------- #
    def scan_models(self) -> None:
        self.set_hint("正在扫两台机器上的模型…")

        def job():
            try:
                data = http_json("/api/llm/scan", timeout=15)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"扫不到模型：{exc}", BAD))
                return
            items, mapping, skipped = [], {}, []
            for host in data.get("hosts") or []:
                if not host.get("ok"):
                    continue
                for m in host.get("models") or []:
                    # 不支持工具调用的模型当不了大脑（选了就 400 does not support tools），
                    # 直接不放出来，免得又选错一次
                    if m.get("tools") is False:
                        skipped.append(m["name"])
                        continue
                    disp = f"{host['label']} · {m['name']}  ({m.get('size')}G)"
                    items.append(disp)
                    mapping[disp] = (host["base_url"], m["name"])
            self.post(lambda: self._models_ok(items, mapping, skipped))
        threading.Thread(target=job, daemon=True).start()

    def _models_ok(self, items: list[str], mapping: dict, skipped: list[str] | None = None) -> None:
        self.model_map = mapping
        self.cmb["values"] = items
        cur = (self.state.get("model") or "")
        cur_base = (CFG.get("llm") or {}).get("base_url") or ""
        picked = None
        for disp, (b, n) in mapping.items():
            if n == cur and b.rstrip("/") == cur_base.rstrip("/"):
                picked = disp
                break
        if not picked:
            for disp, (b, n) in mapping.items():
                if n == cur:
                    picked = disp
                    break
        if picked:
            self.cmb.set(picked)
        elif items:
            self.cmb.current(0)
        tail = f"（已隐藏 {len(skipped)} 个不支持工具调用的：{'、'.join(skipped[:3])}）" if skipped else ""
        self.lbl_model_hint.configure(
            text=f"共 {len(items)} 个可用模型。4B 这类小模型工具一多会挑错工具；"
                 f"点「应用」立刻切过去，不用重启。{tail}")
        self.set_hint(f"模型列表已就绪（{len(items)} 个）", SUB)

    def _pick(self) -> tuple[str, str] | None:
        disp = self.cmb.get()
        if not disp or disp not in self.model_map:
            self.set_hint("先选一个模型", WARN)
            return None
        return self.model_map[disp]

    # ---- 云端 / 自定义 ----
    def _select_tab(self, idx) -> None:
        """切标签页（0/1/2 或 local/cloud/asr）；WZ_TAB=cloud|asr 可强制停在某一页截图。"""
        key = {0: "local", 1: "cloud", 2: "asr", 3: "tts"}.get(idx, idx)
        key = {"cloud": "cloud", "asr": "asr", "tts": "tts", "local": "local"}.get(key, "local")
        force = {"cloud": "cloud", "asr": "asr", "tts": "tts"}.get(os.environ.get("WZ_TAB") or "")
        if force:
            key = force
        if key == getattr(self, "_tab_now", ""):
            return
        bodies = getattr(self, "tab_bodies", {})
        if key not in bodies:
            return
        for k, frm in bodies.items():
            if k != key:
                frm.pack_forget()
        bodies[key].pack(fill="x", pady=(0, 2))
        self._tab_now = key
        for k, p in getattr(self, "tab_btns", {}).items():
            p.set_kind("Dark" if k == key else "Ghost")
        if key == "tts":
            self.load_tts_info()

    def load_llm_info(self) -> None:
        def job():
            try:
                info = http_json("/api/llm", timeout=8)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.lbl_cloud_hint.configure(text=f"读不到模型配置：{exc}"))
                return
            self.post(lambda: self._llm_info_ok(info))
        threading.Thread(target=job, daemon=True).start()

    def _llm_info_ok(self, info: dict) -> None:
        first = not self.presets
        self.llm_info = info
        cur = info.get("current") or {}
        presets = info.get("cloud_presets") or []
        self.presets = {p.get("name"): p for p in presets}
        names = [p.get("name", "") for p in presets]
        if names and list(self.cmb_cloud["values"]) != names:
            self.cmb_cloud["values"] = names
        if names and not self.cmb_cloud.get():
            self.cmb_cloud.set(names[0])

        prov = "openai" if (cur.get("provider") or "ollama") == "openai" else "ollama"
        changed = first or prov != getattr(self, "_ui_prov", None)
        self._ui_prov = prov

        if prov == "openai":
            self.lbl_cur.configure(text=f"当前：{cur.get('model') or '—'}（云端）")
            self.lbl_cur_sub.configure(
                text=f"{cur.get('base_url') or ''}   key {cur.get('key_hint') or '未填写'}")
            if changed:
                self._select_tab(1)
                if not self.ent_base.get():
                    self.ent_base.insert(0, cur.get("base_url") or "")
                if not self.ent_model.get():
                    self.ent_model.insert(0, cur.get("model") or "")
        else:
            self.lbl_cur.configure(text=f"当前：{cur.get('model') or '—'}")
            self.lbl_cur_sub.configure(text=cur.get("base_url") or "")
            if changed:
                self._select_tab(0)

        if first:
            self.lbl_cloud_hint.configure(
                text=f"填好接口地址 / 模型名 / API Key 点「应用」：会先探一次，通了才切过去并保存；"
                     f"Key 只存本机 brain\\config.json。现有 {len(presets)} 个预设。")
            if not self.ent_base.get() and not self.ent_model.get():
                self._on_preset()

    def _on_preset(self, _evt=None) -> None:
        p = (self.presets or {}).get(self.cmb_cloud.get())
        if not p:
            return
        self.ent_base.delete(0, "end")
        self.ent_base.insert(0, p.get("base_url") or "")
        self.ent_model.delete(0, "end")
        self.ent_model.insert(0, p.get("model") or "")
        if (p.get("id") == "custom"):
            self.lbl_cloud_hint.configure(
                text="自定义：填任何 OpenAI 兼容的地址（末尾 /v1），模型名照服务商的写，再贴 Key。")
        else:
            self.lbl_cloud_hint.configure(text=f"已填入 {p.get('name')} 的默认地址，记得补 API Key。")

    # ---- 语音识别 ----
    def load_asr_info(self) -> None:
        def job():
            try:
                info = http_json("/api/asr", timeout=8)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.lbl_asr_hint.configure(text=f"读不到语音识别配置：{exc}"))
                return
            self.post(lambda: self._asr_info_ok(info))
        threading.Thread(target=job, daemon=True).start()

    def _set_asr_mode(self, mode: str) -> None:
        self._asr_mode = mode
        if mode == "cloud":
            self.frm_asr_local.pack_forget()
            self.frm_asr_cloud.pack(fill="x")
            self.btn_md_cloud.set_kind("Accent")
            self.btn_md_local.set_kind("Ghost")
        else:
            self.frm_asr_cloud.pack_forget()
            self.frm_asr_local.pack(fill="x")
            self.btn_md_local.set_kind("Accent")
            self.btn_md_cloud.set_kind("Ghost")

    def _asr_found_label(self, item: dict) -> str:
        kind = "千问" if item.get("kind") == "qwen" else "whisper"
        return f"{kind}：{item.get('name') or ''}   {item.get('path') or ''}"

    def _asr_info_ok(self, info: dict) -> None:
        labels: list[str] = []
        self.asr_map = {}
        for o in info.get("options") or []:
            lab = o.get("label") or ""
            labels.append(lab)
            self.asr_map[lab] = (o.get("backend") or "whisper", o.get("model") or "")
        for item in getattr(self, "asr_found", []):
            lab = self._asr_found_label(item)
            labels.append(lab)
            self.asr_map[lab] = (item.get("kind") or "whisper", item.get("path") or "")

        cur = info.get("current") or {}
        self.asr_py = (info.get("defaults") or {}).get("qwen_python") or cur.get("qwen_python") or ""
        cbe = cur.get("backend") or "whisper"

        # ---- 云端预设 ----
        presets = info.get("cloud_presets") or []
        self.asr_cloud_presets = {p.get("name"): p for p in presets}
        names = list(self.asr_cloud_presets)
        if names and list(self.cmb_asr_cloud["values"]) != names:
            self.cmb_asr_cloud["values"] = names
        cloud = info.get("cloud") or {}
        if names and not self.cmb_asr_cloud.get():
            self.cmb_asr_cloud.set(names[0])

        if cbe == "cloud":
            self._set_asr_mode("cloud")
            if cloud.get("base_url") and not self.ent_ac_base.get():
                self.ent_ac_base.insert(0, cloud["base_url"])
            if cloud.get("model") and not self.ent_ac_model.get():
                self.ent_ac_model.insert(0, cloud["model"])
            self.lbl_asr_cloud_hint.configure(
                text=f"当前在用云端（{cloud.get('model') or '—'}，Key {cloud.get('key_hint') or '未填写'}）。"
                     f"电脑不好就用这条路，头显说完一句大约 1 秒出字，按量计费。")
        else:
            if os.environ.get("WZ_ASR_MODE") != "cloud":     # 只给截图/自测用
                self._set_asr_mode("local")
            tail = ""
            if cur.get("custom"):                   # 现在用的是用户自己文件夹里的模型
                name = os.path.basename(str(cur.get("qwen_dir") or cur.get("model") or "").rstrip("\\/")) or "自定义模型"
                tail = f"自定义：{name}（现在在用）"
                labels = [tail] + labels
                self.asr_map[tail] = (cbe, cur.get("model") or "")
                if list(self.cmb_asr["values"]) != labels:
                    self.cmb_asr["values"] = labels
                self.cmb_asr.set(tail)
            elif labels:
                if list(self.cmb_asr["values"]) != labels:
                    self.cmb_asr["values"] = labels
                hit = ""
                for lab, (be, mo) in self.asr_map.items():
                    cmo = cur.get("model") or ""
                    if be == cbe and (be == "whisper" and mo in ("", "small", cmo)
                                      or be == "qwen" and (mo or "") == cmo):
                        hit = lab
                        break
                self.cmb_asr.set(hit or labels[0])
            if not labels:
                self.cmb_asr["values"] = ["（还没读到本机模型，点「扫一遍本机」）"]
                self.cmb_asr.current(0)
            if cur:
                self._asr_label(cur)

    def scan_asr_models(self) -> None:
        """在用户自己电脑上找现成的语音模型，找到就追加到下拉框里。"""
        self.lbl_asr_hint.configure(text="正在扫本机…（找 whisper 的 model.bin 和千问权重，最多十几秒）")

        def job():
            try:
                r = http_json("/api/asr/scan", timeout=90)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.lbl_asr_hint.configure(text=f"扫描失败：{exc}"[:160]))
                return

            def done():
                found = r.get("found") or []
                self.asr_found = found
                self.load_asr_info()
                if found:
                    self.lbl_asr_hint.configure(
                        text=f"扫到 {len(found)} 个本机模型，已加进下拉框；选一个点「应用」就用它。")
                else:
                    self.lbl_asr_hint.configure(
                        text="没扫到现成的模型。可以点「选文件夹…」自己指到模型文件夹。")
            self.post(done)
        threading.Thread(target=job, daemon=True).start()

    def _on_asr_preset(self, _evt=None) -> None:
        p = (getattr(self, "asr_cloud_presets", {}) or {}).get(self.cmb_asr_cloud.get())
        if not p:
            return
        if p.get("base_url"):
            self.ent_ac_base.delete(0, "end")
            self.ent_ac_base.insert(0, p["base_url"])
        if p.get("model"):
            self.ent_ac_model.delete(0, "end")
            self.ent_ac_model.insert(0, p["model"])
        if p.get("id") == "custom":
            self.lbl_asr_cloud_hint.configure(
                text="自定义：填任何 OpenAI 兼容的地址（一般以 /v1 结尾），模型名照服务商写的填，再贴 Key。")
        else:
            self.lbl_asr_cloud_hint.configure(text=f"已填 {p.get('name')} 的默认地址，补上 API Key 就能用。")

    def apply_asr_cloud(self) -> None:
        base = self.ent_ac_base.get().strip()
        model = self.ent_ac_model.get().strip()
        key = self.ent_ac_key.get().strip()
        if not base or not model:
            self.lbl_asr_cloud_hint.configure(text="先把接口地址和模型名填上。")
            return
        self.lbl_asr_cloud_hint.configure(text="正在探这个地址（顺便验 Key）…")

        def job():
            body = {"backend": "cloud", "base_url": base, "model": model, "api_key": key}
            try:
                r = http_json("/api/asr", body, timeout=40)
                if not r.get("ok"):
                    msg = str(r.get("error") or "未知原因")[:200]
                    self.post(lambda: self.lbl_asr_cloud_hint.configure(text=f"没切成：{msg}"))
                    return
            except urllib.error.HTTPError as exc:
                msg = exc.read().decode("utf-8", "replace")
                try:
                    msg = json.loads(msg).get("error") or msg
                except Exception:
                    pass
                self.post(lambda: self.lbl_asr_cloud_hint.configure(text=f"没切成：{msg}"[:200]))
                return
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.lbl_asr_cloud_hint.configure(text=f"没切成：{exc}"[:200]))
                return
            self.post(lambda: (self.lbl_asr_cloud_hint.configure(
                text=f"已切到云端 {model}。头显说一句试一下。"),
                self.load_asr_info(),
                self._chat_line("系统", f"语音识别已切到云端：{model}")))
        threading.Thread(target=job, daemon=True).start()

    def test_asr_cloud(self) -> None:
        base = self.ent_ac_base.get().strip()
        if not base:
            self.lbl_asr_cloud_hint.configure(text="先填接口地址。")
            return
        self.lbl_asr_cloud_hint.configure(text="正在探…")

        def job():
            try:
                r = http_json("/api/asr/cloud/probe",
                              {"base_url": base, "api_key": self.ent_ac_key.get().strip()},
                              timeout=20)
                p = r.get("probe") or {}
                txt = ("通：" if p.get("ok") else "不通：") + str(p.get("detail") or "")
            except Exception as exc:  # noqa: BLE001
                txt = f"探不动：{exc}"[:160]
            self.post(lambda: self.lbl_asr_cloud_hint.configure(text=txt))
        threading.Thread(target=job, daemon=True).start()

    def _asr_label(self, cur: dict) -> None:
        """按 /api/state 里的 asr 字段刷新状态文字（3 秒一次，加载进度能看到）。"""
        if (cur.get("backend") or "whisper") == "cloud":
            ok = cur.get("ready")
            self.lbl_asr_hint.configure(
                text=f"当前：云端 {cur.get('model') or '—'}"
                     f"（{cur.get('base_url') or ''}，Key {cur.get('key_hint') or '未填写'}，"
                     f"{'可以用了' if ok else '还缺 Key 或地址'}）。"
                     f"电脑弱就走云端，不占本机显卡。")
            return
        if (cur.get("backend") or "whisper") == "qwen":
            name = cur.get("qwen_model") or cur.get("model") or "0.6B"
            if cur.get("ready"):
                load = f"，加载 {cur.get('load_s')}s" if cur.get("load_s") else ""
                st = f"已就绪{load}"
            elif cur.get("loading"):
                st = "正在加载模型（十几秒，别急）"
            else:
                st = "还没启动"
            if cur.get("error"):
                st = f"出错：{str(cur['error'])[:80]}"
            who = (f"自定义 {name}" if cur.get("custom") else f"Qwen3-ASR-{name}")
            self.lbl_asr_hint.configure(
                text=f"当前：千问 {who}（{st}）。跑本机显卡，热起来一句不到 1 秒；"
                     f"切过来第一次要等它加载。")
        else:
            dev = cur.get("device") or "auto"
            how = {"cuda": "显卡 float16", "cpu": "CPU int8"}.get(dev, dev)
            st = "已就绪" if cur.get("ready") else "还没加载（说一句就加载）"
            ref = str(cur.get("model") or "small")
            name = os.path.basename(ref.rstrip("\\/")) if cur.get("custom") else ref
            if name.lower().startswith("faster-whisper"):   # 别显示成 faster-whisper faster-whisper-large-v3
                shown = name
            else:
                shown = f"faster-whisper {name}"
            self.lbl_asr_hint.configure(
                text=f"当前：{shown}（{how}，{st}）。"
                     f"有显卡时自动走显卡、热起来一句 0.2 秒；机器上没 CUDA 就自动退 CPU，一样能用。")

    def apply_asr(self) -> None:
        lab = self.cmb_asr.get()
        pick = self.asr_map.get(lab)
        if not pick:
            self.set_hint("先选一个语音识别", WARN)
            return
        be, mo = pick
        self.set_hint(f"正在切到 {lab.split('（')[0]}…", WARN)

        def job():
            body = {"backend": be}
            if be == "qwen":
                body["model"] = mo
            elif asr_is_path(mo):
                body["model"] = mo
            try:
                r = http_json("/api/asr", body, timeout=30)
            except urllib.error.HTTPError as exc:
                msg = exc.read().decode("utf-8", "replace")
                try:
                    msg = json.loads(msg).get("error") or msg
                except Exception:
                    pass
                self.post(lambda: self.set_hint(f"切换失败：{msg}"[:160], BAD))
                return
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"切换失败：{exc}"[:160], BAD))
                return
            if not r.get("ok"):
                msg = (r.get("error") or "未知错误")[:160]
                self.post(lambda: self.set_hint(f"切换失败：{msg}", BAD))
                return
            self.post(lambda: (self.set_hint("已切换，正在加载语音模型…", OK),
                               self.load_asr_info(),
                               self._chat_line("系统", f"语音识别已切到 {lab.split('（')[0]}")))
        threading.Thread(target=job, daemon=True).start()

    def custom_asr(self, default: str = "whisper") -> None:
        """让用户直接指自己硬盘上的语音模型文件夹（不用非得是我们预置的那三档）。"""
        win = tk.Toplevel(self.root)
        win.title("用自己的语音模型")
        win.configure(bg=CARD)
        win.transient(self.root)
        win.resizable(False, False)

        head = tk.Frame(win, bg=CARD)
        head.pack(fill="x", padx=22, pady=(20, 0))
        tk.Label(head, text="用你自己的语音模型", bg=CARD, fg=TXT,
                 font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        tk.Label(head, text="指到硬盘上的模型文件夹就行，不一定非得用我们预置的那三档",
                 bg=CARD, fg=SUB, font=FONT_S).pack(anchor="w", pady=(5, 0))

        frm = tk.Frame(win, bg=CARD)
        frm.pack(fill="both", expand=True, padx=22, pady=(14, 20))

        kind = tk.StringVar(value=(default or "whisper"))
        path_var = tk.StringVar()
        py_var = tk.StringVar(value=(self.asr_py or ""))

        ttk.Label(frm, text="是哪一种模型", style="Sub.Card.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        rowk = ttk.Frame(frm)
        rowk.grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(rowk, text="faster-whisper（CTranslate2 模型）", value="whisper",
                        variable=kind).pack(side="left")
        ttk.Radiobutton(rowk, text="千问 Qwen3-ASR", value="qwen",
                        variable=kind).pack(side="left", padx=(12, 0))

        ttk.Label(frm, text="模型文件夹", style="Sub.Card.TLabel").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(10, 2))
        ent = ttk.Entry(frm, textvariable=path_var, width=58, font=FONT_S)
        ent.grid(row=3, column=0, columnspan=2, sticky="we")
        btn(frm, text="浏览…", style="Ghost.TButton",
                   command=lambda: self._pick_dir(path_var)).grid(row=3, column=2, padx=(6, 0))

        lbl_py = ttk.Label(frm, text="跑千问的 python（要装了 transformers + qwen-asr）",
                           style="Sub.Card.TLabel")
        ent_py = ttk.Entry(frm, textvariable=py_var, width=58, font=FONT_S)
        btn_py = btn(frm, text="浏览…", style="Ghost.TButton",
                            command=lambda: self._pick_py(py_var))

        lbl_tip = ttk.Label(frm, text="whisper 认文件夹里的 model.bin；千问认 config.json + *.safetensors。"
                                     "选好可以先「探一下」。",
                            style="Sub.Card.TLabel", wraplength=430, justify="left")
        lbl_tip.grid(row=6, column=0, columnspan=3, sticky="w", pady=(10, 2))
        lbl_probe = ttk.Label(frm, text="", style="Sub.Card.TLabel", wraplength=430, justify="left")
        lbl_probe.grid(row=7, column=0, columnspan=3, sticky="w")

        def sync_kind() -> None:
            if kind.get() == "qwen":
                lbl_py.grid(row=4, column=0, columnspan=3, sticky="w", pady=(10, 2))
                ent_py.grid(row=5, column=0, columnspan=2, sticky="we")
                btn_py.grid(row=5, column=2, padx=(6, 0))
            else:
                for w in (lbl_py, ent_py, btn_py):
                    w.grid_remove()

        rowb = ttk.Frame(frm)
        rowb.grid(row=8, column=0, columnspan=3, sticky="we", pady=(12, 0))
        btn(rowb, text="取消", style="Ghost.TButton",
                   command=win.destroy).pack(side="right")
        btn_ok = btn(rowb, text="就用这个", style="Accent.TButton")
        btn_ok.pack(side="right", padx=(0, 6))
        btn(rowb, text="探一下", style="Ghost.TButton",
                   command=lambda: probe()).pack(side="left")

        def probe() -> None:
            p = path_var.get().strip()
            if not p:
                lbl_probe.configure(text="先选一个文件夹")
                return

            def job():
                try:
                    r = http_json("/api/asr/probe", {"path": p}, timeout=10)
                    info = r.get("probe") or {}
                    mark = "✓ " if info.get("ok") else "✗ "
                    self.post(lambda: lbl_probe.configure(text=mark + str(info.get("detail") or "")))
                    if info.get("ok") and info.get("kind") in ("whisper", "qwen"):
                        k = info["kind"]
                        self.post(lambda: (kind.set(k), sync_kind()))
                        if k == "whisper" and info.get("path") != p:
                            self.post(lambda: path_var.set(info["path"]))
                except Exception as exc:  # noqa: BLE001
                    self.post(lambda: lbl_probe.configure(text=f"探不通：{exc}"[:160]))

            threading.Thread(target=job, daemon=True).start()

        def submit() -> None:
            p = path_var.get().strip()
            if not p:
                lbl_probe.configure(text="先选一个模型文件夹")
                return
            body = {"backend": kind.get(), "model": p}
            if kind.get() == "qwen":
                body["qwen_python"] = py_var.get().strip()
            btn_ok.configure(state="disabled")
            lbl_probe.configure(text="正在切换，千问第一次要加载十几秒…")

            def job():
                try:
                    r = http_json("/api/asr", body, timeout=60)
                    ok = bool(r.get("ok"))
                    msg = "" if ok else str(r.get("error") or "切换失败")[:200]
                except Exception as exc:  # noqa: BLE001
                    ok, msg = False, str(exc)[:200]

                def done():
                    btn_ok.configure(state="normal")
                    if ok:
                        lbl_probe.configure(text="已切过去")
                        self.set_hint("语音识别已换成你自己的模型", OK)
                        self._chat_line("系统", "语音识别已换成你自己的模型")
                        self.load_asr_info()
                        win.after(400, win.destroy)
                    else:
                        lbl_probe.configure(text="没换成：" + msg)

                self.post(done)

            threading.Thread(target=job, daemon=True).start()

        btn_ok.configure(command=submit)
        sync_kind()
        win.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - win.winfo_width()) // 2)
        y = self.root.winfo_rooty() + 80
        win.geometry(f"+{x}+{y}")
        win.grab_set()

    def _pick_dir(self, var: "tk.StringVar") -> None:
        d = filedialog.askdirectory(parent=self.root, title="选你的语音模型文件夹")
        if d:
            var.set(os.path.normpath(d))

    def _pick_py(self, var: "tk.StringVar") -> None:
        f = filedialog.askopenfilename(parent=self.root, title="选装了 qwen-asr 的 python.exe",
                                       filetypes=[("python", "python.exe"), ("所有文件", "*.*")])
        if f:
            var.set(os.path.normpath(f))

    def _cloud_body(self) -> dict | None:
        base = self.ent_base.get().strip()
        model = self.ent_model.get().strip()
        if not base or not model:
            self.set_hint("接口地址和模型名都要填", WARN)
            return None
        body = {"provider": "openai", "base_url": base, "model": model}
        key = self.ent_key.get().strip()
        if key:
            body["api_key"] = key
        return body

    def apply_cloud(self) -> None:
        body = self._cloud_body()
        if not body:
            return
        self.set_hint(f"正在切到云端 {body['model']}…", WARN)

        def job():
            try:
                r = http_json("/api/llm", body, timeout=25)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"切换失败：{exc}"[:160], BAD))
                return
            if r.get("ok"):
                self.ent_key.delete(0, "end")
                self.post(lambda: (self.set_hint(f"已切到云端 {body['model']}", OK),
                                   self._chat_line("系统", f"大脑已换到云端模型 {body['model']}"),
                                   self.load_llm_info()))
            else:
                msg = r.get("error") or "未知错误"
                self.post(lambda: self.set_hint(f"切换失败：{msg}"[:160], BAD))
        threading.Thread(target=job, daemon=True).start()

    def test_cloud(self) -> None:
        body = self._cloud_body()
        if not body:
            return
        self.set_hint(f"正在试云端 {body['model']}…", WARN)

        def job():
            try:
                r = http_json("/api/llm/test", body, timeout=120)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"测试失败：{exc}"[:160], BAD))
                return
            if r.get("ok"):
                said = (r.get("say") or "").strip()
                tail = f"，{r.get('ms')}ms 回了「{said}」" if said else ""
                self.post(lambda: (self.set_hint(f"{body['model']} 正常{tail}", OK),
                                   self._chat_line("系统", f"云端 {body['model']} 探针通过{tail}")))
            else:
                msg = (r.get("error") or "探针失败")[:200]
                self.post(lambda: (self.set_hint(f"不行：{msg}"[:160], BAD),
                                   self._chat_line("系统", f"云端探针失败：{msg}")))
        threading.Thread(target=job, daemon=True).start()

    def clear_key(self) -> None:
        def job():
            try:
                http_json("/api/llm", {"clear_key": True, "provider": "openai"}, timeout=15)
            except Exception:
                pass
            self.post(lambda: (self.set_hint("已清掉保存的 Key", SUB), self.load_llm_info()))
        threading.Thread(target=job, daemon=True).start()

    # ---- 本地 ----
    def apply_local(self) -> None:
        pick = self._pick()
        if not pick:
            return
        base, name = pick
        self.set_hint(f"正在把大脑切到 {name}…", WARN)

        def job():
            try:
                r = http_json("/api/llm", {"provider": "ollama", "base_url": base,
                                           "model": name}, timeout=20)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"切换失败：{exc}"[:160], BAD))
                return
            if r.get("ok"):
                self.post(lambda: (self.set_hint(f"已切到 {name}", OK),
                                   self._chat_line("系统", f"大脑已换到 {name}（{base}）"),
                                   self.load_llm_info()))
            else:
                msg = r.get("error") or "未知错误"
                self.post(lambda: self.set_hint(f"切换失败：{msg}"[:160], BAD))
        threading.Thread(target=job, daemon=True).start()

    def test_local(self) -> None:
        pick = self._pick()
        if not pick:
            return
        base, name = pick
        self.set_hint(f"正在试 {name}…", WARN)

        def job():
            try:
                r = http_json("/api/llm/test", {"provider": "ollama", "base_url": base,
                                                "model": name}, timeout=120)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"测试失败：{exc}"[:160], BAD))
                return
            if r.get("ok"):
                said = (r.get("say") or r.get("reply") or "").strip()
                tail = f"，{r.get('ms')}ms 回了「{said}」" if said else ""
                self.post(lambda: (self.set_hint(f"{name} 正常{tail}", OK),
                                   self._chat_line("系统", f"{name} 探针通过{tail}")))
            else:
                msg = r.get("error") or "探针失败"
                self.post(lambda: self.set_hint(f"{name} 不行：{msg}"[:160], BAD))
        threading.Thread(target=job, daemon=True).start()

    # ---------------------------- 语音合成（念白） ------------------------ #
    def load_tts_info(self) -> None:
        def job():
            try:
                info = http_json("/api/tts", timeout=8)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.lbl_tts_hint.configure(text=f"读不到念白配置：{exc}"))
                return
            self.post(lambda: self._tts_info_ok(info))
        threading.Thread(target=job, daemon=True).start()

    def _tts_info_ok(self, info: dict) -> None:
        cur = info.get("current") or {}
        self.tts_info = cur
        if not self.ent_tts_base.get():
            self.ent_tts_base.insert(0, cur.get("base_url") or "http://127.0.0.1:9880")
        if not self.ent_tts_dir.get() and cur.get("dir"):
            self.ent_tts_dir.insert(0, cur.get("dir") or "")
        self._tts_paint(cur)

    def _tts_paint(self, cur: dict) -> None:
        alive = bool(cur.get("running"))
        if alive:
            state, color = "当前念白：你的声音（9880 已连上）", OK
        else:
            state, color = "当前念白：你的声音（9880 没开，念白这会儿不会有声音）", WARN
        self.lbl_tts_state.configure(text=state, fg=color)

        ref = "随包干音" if cur.get("ref_is_bundled") else "它目录里的干音"
        self.lbl_tts_hint.configure(
            text=f"音源固定：{ref} {cur.get('ref_audio_mb') or 0} MB · 参考话 {(cur.get('prompt_text') or '')[:14]}…")

    def _pick_tts_dir(self) -> None:
        d = filedialog.askdirectory(title="选 GPT-SoVITS 的文件夹（里面有 api_v2.py）")
        if d:
            self.ent_tts_dir.delete(0, "end")
            self.ent_tts_dir.insert(0, d)

    def tts_detect(self) -> None:
        if not self.brain_up:
            self.set_hint("后台没在跑，先点「启动大脑」", BAD)
            return
        self.set_hint("正在找本机的 GPT-SoVITS…", WARN)

        def job():
            try:
                r = http_json("/api/tts/detect", timeout=45)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"检测失败：{exc}"[:160], BAD))
                return
            self.post(lambda: self._tts_detect_ok(r))
        threading.Thread(target=job, daemon=True).start()

    def _tts_detect_ok(self, r: dict) -> None:
        found = r.get("found") or []
        alive = bool(r.get("port_open"))
        if found:
            sug = r.get("suggest") or found[0].get("path") or ""
            self.ent_tts_dir.delete(0, "end")
            self.ent_tts_dir.insert(0, sug)
            names = "、".join((f.get("name") or "")[:22] for f in found[:3])
            self.set_hint(f"找到 {len(found)} 个 GPT-SoVITS：{names}" + ("（9880 已在跑）" if alive else ""),
                          OK)
            self.lbl_tts_hint.configure(
                text=f"已填目录：{sug} —— 直接点「启动服务」，起来后点「应用」和「试听」。")
        elif alive:
            self.set_hint("9880 已经在跑，服务是通的，点「应用」就行", OK)
        else:
            self.set_hint("没扫到 api_v2.py，点「选文件夹…」指到 GPT-SoVITS 根目录", WARN)
            self.lbl_tts_hint.configure(
                text="提示：目录里要有 api_v2.py；它下面的 runtime\\python.exe 用来启动服务。")

    def tts_start(self) -> None:
        d = self.ent_tts_dir.get().strip().strip('"')
        if not d:
            self.set_hint("先「自动检测」或「选文件夹…」", WARN)
            return
        if not self.brain_up:
            self.set_hint("后台没在跑，先点「启动大脑」", BAD)
            return
        self.set_hint("正在拉起音色服务，第一次大约 1 分钟…", WARN)

        def job():
            try:
                r = http_json("/api/tts/start", {"dir": d}, timeout=180)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"启动失败：{exc}"[:160], BAD))
                return
            if r.get("ok"):
                self.post(lambda: (self.set_hint(
                    "音色服务已就绪" + ("（本来就在跑）" if r.get("already") else
                                     f"（{r.get('seconds')}s）"), OK), self.load_tts_info()))
            else:
                msg = r.get("detail") or r.get("error") or "起不来"
                self.post(lambda: self.set_hint(f"启动失败：{msg}"[:200], BAD))
        threading.Thread(target=job, daemon=True).start()

    def apply_tts(self) -> None:
        if not self.brain_up:
            self.set_hint("后台没在跑，先点「启动大脑」", BAD)
            return
        body = {"provider": "gptsovits",
                "base_url": self.ent_tts_base.get().strip() or "http://127.0.0.1:9880",
                "dir": self.ent_tts_dir.get().strip()}
        self.set_hint("正在保存并试一次…", WARN)

        def job():
            try:
                r = http_json("/api/tts", body, timeout=20)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"保存失败：{exc}"[:160], BAD))
                return
            if not r.get("ok"):
                msg = r.get("error") or "保存失败"
                self.post(lambda: self.set_hint(str(msg)[:200], BAD))
                return
            p = {}
            try:
                p = http_json("/api/tts/probe", {"base_url": body["base_url"]}, timeout=120).get("probe") or {}
            except Exception as exc:  # noqa: BLE001
                p = {"ok": False, "detail": str(exc)[:150]}
            self.post(lambda: (self._tts_info_ok({"current": r.get("current") or {}}),
                               self.set_hint(("已切到你的声音，" + (p.get("detail") or "")) if p.get("ok")
                                             else ("已保存；但服务念不出来：" + str(p.get("detail")))[:200],
                                             OK if p.get("ok") else WARN)))
        threading.Thread(target=job, daemon=True).start()

    def tts_preview(self) -> None:
        """试听：让后台合成一句，落成临时 wav 直接播，不用打开播放器。"""
        if not self.brain_up:
            self.set_hint("后台没在跑，先点「启动大脑」", BAD)
            return
        self.set_hint("正在合成试听…", WARN)

        def job():
            try:
                data = http_bytes("/api/tts/preview", {"text": "你好，我是文竹。今天想让我帮你做点什么？"})
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"试听失败：{exc}"[:160], BAD))
                return
            try:
                out = os.path.join(tempfile.gettempdir(), "文竹-试听.wav")
                with open(out, "wb") as f:
                    f.write(data)
                if data[:4] == b"RIFF":
                    import winsound
                    winsound.PlaySound(out, winsound.SND_FILENAME | winsound.SND_ASYNC)
                    self.post(lambda: self.set_hint(f"正在播放试听（{len(data)//1024} KB）", OK))
                else:
                    self.post(lambda: self.set_hint("合成出来的不是 wav，看看后台日志", WARN))
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: self.set_hint(f"播放失败：{exc}"[:160], BAD))
        threading.Thread(target=job, daemon=True).start()

    # ---------------------------- 对话 ---------------------------------- #
    def send_chat(self) -> None:
        text = self.ent.get().strip()
        if not text:
            return
        if not self.brain_up:
            self.set_hint("后台没在跑，先点「启动大脑」", BAD)
            return
        self.ent.delete(0, "end")
        self._chat_line("你", text)
        self.btn_send.configure(state="disabled")
        self.set_hint("它在想…", WARN)

        def job():
            t0 = time.time()
            try:
                r = http_json("/api/chat", {"text": text, "sid": "console"}, timeout=300)
            except Exception as exc:  # noqa: BLE001
                self.post(lambda: (self.btn_send.configure(state="normal"),
                                   self.set_hint(f"出错：{exc}", BAD)))
                return
            dt = time.time() - t0
            ans = (r.get("text") or "").strip() or "（空）"
            self.post(lambda: (self.btn_send.configure(state="normal"),
                               self._chat_line("文竹", f"{ans}   ·{dt:.1f}s"),
                               self.set_hint("说完了", SUB),
                               self.refresh_state()))
        threading.Thread(target=job, daemon=True).start()

    # ---------------------------- 启停 ---------------------------------- #
    def start_brain(self) -> None:
        if REMOTE:
            self.post(lambda: self.set_hint(f"大脑在 {BASE} 那台电脑上跑，这里只负责看和用", SUB))
            return
        if port_open():
            self.post(lambda: self.set_hint("大脑本来就在跑", SUB))
            self.post(self.refresh_state)
            return
        py = RUNTIME_PY
        if not os.path.isfile(py):
            self.post(lambda: self.set_hint("找不到内置 python（runtime），后台起不来", BAD))
            return
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        err = os.path.join(BRAIN_DIR, "log", "server.err.log")
        # 老日志是 GBK 写的：换 UTF-8 之前先挪走，别让同一个文件里混两种编码
        for f in (LOG_PATH, err):
            try:
                if os.path.isfile(f) and os.path.getsize(f) > 0:
                    os.replace(f, f + ".old")
            except Exception:
                pass
        with open(LOG_PATH, "ab") as fo, open(err, "ab") as fe:
            p = subprocess.Popen([py, "-u", "server.py"], cwd=BRAIN_DIR,
                                 stdout=fo, stderr=fe, creationflags=CREATE_NO_WINDOW,
                                 env=utf8_env())
        self.spawned_pid = p.pid
        self.post(lambda: self.set_hint("正在起后台…", WARN))
        for _ in range(40):
            time.sleep(1)
            if port_open():
                self.post(lambda: self.set_hint("后台起来了", OK))
                self.post(self.refresh_state)
                return
        self.post(lambda: self.set_hint("后台没起来，看下面日志 / brain\\log\\server.err.log", BAD))

    def stop_brain(self) -> None:
        if REMOTE:
            self.post(lambda: self.set_hint(f"大脑在 {BASE} 那台电脑上跑，要停请到那台机器上操作", SUB))
            return
        self.post(lambda: self.set_hint("正在停后台…", WARN))
        try:
            http_json(f"/api/shutdown?token={TOKEN}", body={}, timeout=5)
        except Exception:
            pass
        for _ in range(12):
            time.sleep(0.5)
            if not port_open():
                self.post(lambda: (self.set_hint("后台已停止", SUB), self._state_fail()))
                return
        # 还活着就强杀
        ps("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*brain\\server.py*' -or "
           "$_.CommandLine -like '*brain/server.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        time.sleep(1)
        ok = not port_open()
        self.post(lambda: (self.set_hint("后台已停止" if ok else "停不掉，可能被别的程序占用", SUB if ok else BAD),
                           self._state_fail() if ok else None))

    def restart_brain(self) -> None:
        self.stop_brain()
        self.start_brain()

    def restart_node(self) -> None:
        if REMOTE:
            self.post(lambda: self.set_hint("这里连的是别处的大脑；本机受控端请在计划任务 LanAgentNode 里重启", SUB))
            return
        self.set_hint("正在重启本机受控端…", WARN)

        def job():
            ps("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*node\\agent.py*' -or "
               "$_.CommandLine -like '*node/agent.py*' -or $_.Name -eq 'wenzhu-node.exe' } | "
               "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
            time.sleep(1)
            if not os.path.isfile(RUNTIME_PY):
                self.post(lambda: self.set_hint("找不到内置 python（runtime）", BAD))
                return
            log = os.path.join(NODE_DIR, "node.out.log")
            with open(log, "ab") as fo:
                subprocess.Popen([RUNTIME_PY, "-u", "agent.py", "--brain", f"127.0.0.1:{PORT}"],
                                 cwd=NODE_DIR, stdout=fo, stderr=subprocess.STDOUT,
                                 creationflags=CREATE_NO_WINDOW, env=utf8_env())
            for _ in range(15):
                time.sleep(1)
                try:
                    st = http_json("/api/state", timeout=3)
                except Exception:
                    continue
                if any(p.get("online") and p.get("name", "").lower() == "wenzhuhero"
                       for p in st.get("pcs") or []):
                    self.post(lambda: (self.set_hint("本机受控端回来了", OK), self.refresh_state()))
                    return
            self.post(lambda: self.set_hint("受控端没连上，看 node\\node.out.log", WARN))
        threading.Thread(target=job, daemon=True).start()

    def _settle_top(self) -> None:
        """只置顶打开这一下：没勾「置顶」就自动落回普通层，之后的软件该谁在上谁在上。"""
        try:
            if not self.pin_var.get():
                self.root.attributes("-topmost", False)
        except Exception:
            pass

    def _toggle_pin(self) -> None:
        try:
            on = bool(self.pin_var.get())
            self.root.attributes("-topmost", on)
            if on:
                self.root.lift()
            self.set_hint("已置顶：永远在最上层" if on else "已取消置顶", SUB)
        except Exception:
            pass

    def open_web(self) -> None:
        import webbrowser
        webbrowser.open(f"{BASE}/?token={TOKEN}")

    # ---------------------------------------------------------------- #
    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    main()






