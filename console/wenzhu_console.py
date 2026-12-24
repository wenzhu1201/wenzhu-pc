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
import threading
import time
import urllib.error
import urllib.request

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

APP_TITLE = "文竹 PC"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

BG = "#f4f5f7"
CARD = "#ffffff"
LINE = "#dfe3e8"
TXT = "#1f2328"
SUB = "#6b7280"
ACCENT = "#1f6f5c"
OK = "#12a150"
WARN = "#e08700"
BAD = "#e5484d"

FONT = ("Microsoft YaHei UI", 10)
FONT_S = ("Microsoft YaHei UI", 9)
FONT_B = ("Microsoft YaHei UI", 10, "bold")
FONT_T = ("Microsoft YaHei UI", 14, "bold")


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
RUNTIME_PY = os.path.join(ROOT, "runtime", "Scripts", "python.exe")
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
TOKEN = SRV.get("token") or "wenzhu-lan-token"
BASE = f"http://127.0.0.1:{PORT}"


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
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w = max(1000, min(1300, sw - 90))
        h = max(640, min(900, sh - 110))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 4)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(980, 620)
        self.root.resizable(True, True)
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
        st.configure("TFrame", background=BG)
        st.configure("Card.TFrame", background=CARD, relief="flat")
        st.configure("TLabel", background=BG, foreground=TXT)
        st.configure("Card.TLabel", background=CARD, foreground=TXT)
        st.configure("Sub.Card.TLabel", background=CARD, foreground=SUB, font=FONT_S)
        st.configure("Title.TLabel", background=CARD, foreground=TXT, font=FONT_T)
        st.configure("H.TLabel", background=CARD, foreground=SUB, font=("Microsoft YaHei UI", 9, "bold"))
        st.configure("TButton", padding=(12, 6), font=FONT_S)
        st.configure("Accent.TButton", padding=(14, 7), font=FONT_B,
                     background=ACCENT, foreground="#ffffff", borderwidth=0)
        st.map("Accent.TButton", background=[("active", "#19594b"), ("disabled", "#9fb6b0")])
        st.configure("Ghost.TButton", padding=(10, 6), font=FONT_S, background="#eef0f3")
        st.map("Ghost.TButton", background=[("active", "#e2e5ea")])
        st.configure("TCombobox", padding=4)
        st.configure("Treeview", background=CARD, fieldbackground=CARD, rowheight=26,
                     font=FONT_S, borderwidth=0)
        st.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"),
                     background="#f0f2f4", foreground=SUB, relief="flat")
        st.map("Treeview", background=[("selected", "#dcece7")], foreground=[("selected", TXT)])

    def _card(self, parent, title: str) -> ttk.Frame:
        outer = ttk.Frame(parent, style="Card.TFrame")
        outer.configure(borderwidth=1, relief="solid")
        head = ttk.Frame(outer, style="Card.TFrame")
        head.pack(fill="x", padx=14, pady=(12, 4))
        ttk.Label(head, text=title, style="H.TLabel").pack(side="left")
        body = ttk.Frame(outer, style="Card.TFrame")
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        outer._head = head  # type: ignore[attr-defined]
        outer._body = body  # type: ignore[attr-defined]
        return outer

    # ---------------------------- 界面 ---------------------------------- #
    def _build(self) -> None:
        # 顶部条
        top = tk.Frame(self.root, bg=CARD, height=64)
        top.pack(fill="x", side="top")
        top.pack_propagate(False)
        tk.Frame(self.root, bg=LINE, height=1).pack(fill="x", side="top")

        tk.Label(top, text="文竹", bg=CARD, fg=TXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(side="left", padx=(20, 8), pady=12)
        tk.Label(top, text="局域网电脑管家 · 控制台", bg=CARD, fg=SUB, font=FONT_S
                 ).pack(side="left", pady=(22, 0))

        right = tk.Frame(top, bg=CARD)
        right.pack(side="right", padx=16, pady=10)
        ttk.Button(right, text="打开网页版", style="Ghost.TButton",
                   command=self.open_web).pack(side="right", padx=(8, 0))

        # 状态灯
        lights = tk.Frame(top, bg=CARD)
        lights.pack(side="right", padx=8)
        self.dot_brain = self._light(lights, "大脑")
        self.dot_nodes = self._light(lights, "受控电脑")
        self.dot_head = self._light(lights, "头显")

        # 主体（先让底部按钮和日志占住底边，中间那块吃剩下的空间）
        self._build_footer()
        self._build_log()

        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=16, pady=(14, 8))
        body.columnconfigure(0, weight=56)
        body.columnconfigure(1, weight=44)
        body.rowconfigure(0, weight=1)

        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(0, weight=1)
        right.rowconfigure(1, weight=0, minsize=180)
        right.columnconfigure(0, weight=1)

        self._build_model(left)
        self._build_pcs(right)
        self._build_chat(right)

        self.set_hint("正在连后台…")

    def _light(self, parent, name: str) -> dict:
        box = tk.Frame(parent, bg=CARD)
        box.pack(side="left", padx=9)
        dot = tk.Canvas(box, width=9, height=9, bg=CARD, highlightthickness=0)
        dot.pack(side="left", padx=(0, 6), pady=4)
        c = dot.create_oval(1, 1, 8, 8, fill="#c9ced6", outline="")
        lab = tk.Label(box, text=name, bg=CARD, fg=SUB, font=FONT_S)
        lab.pack(side="left")
        return {"canvas": dot, "oval": c, "label": lab}

    def _light_set(self, light: dict, on: bool, text: str | None = None, warn: bool = False) -> None:
        color = BAD if (not on and not warn) else (WARN if warn else OK)
        light["canvas"].itemconfig(light["oval"], fill=color)
        if text is not None:
            light["label"].configure(text=text)

    def _build_model(self, parent) -> None:
        card = self._card(parent, "大脑用哪个模型 · 用谁的耳朵认字")
        card.grid(row=0, column=0, sticky="nsew")
        b = card._body  # type: ignore[attr-defined]

        self.lbl_cur = ttk.Label(b, text="当前：—", style="Card.TLabel", font=FONT_B)
        self.lbl_cur.pack(anchor="w")
        self.lbl_cur_sub = ttk.Label(b, text="", style="Sub.Card.TLabel")
        self.lbl_cur_sub.pack(anchor="w", pady=(2, 8))

        nb = ttk.Notebook(b)
        nb.pack(fill="x")
        self.nb = nb

        # ---- 本地（ollama） ----
        tab1 = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab1, text=" 本机 / 3080Ti  ")

        self.cmb = ttk.Combobox(tab1, values=[], state="readonly", font=FONT_S)
        self.cmb.pack(fill="x", pady=(8, 0))

        r1 = ttk.Frame(tab1, style="Card.TFrame")
        r1.pack(fill="x", pady=(8, 0))
        ttk.Button(r1, text="应用", style="Accent.TButton",
                   command=self.apply_local).pack(side="right")
        ttk.Button(r1, text="测一下", style="Ghost.TButton",
                   command=self.test_local).pack(side="right", padx=(0, 6))
        ttk.Button(r1, text="刷新列表", style="Ghost.TButton",
                   command=self.scan_models).pack(side="right", padx=(0, 6))

        self.lbl_model_hint = ttk.Label(tab1, text="", style="Sub.Card.TLabel",
                                        wraplength=520, justify="left")
        self.lbl_model_hint.pack(anchor="w", pady=(8, 0))
        tab1.bind("<Configure>",
                  lambda e: self.lbl_model_hint.configure(wraplength=max(220, e.width - 10)))

        # ---- 云端 / 自定义 ----
        tab2 = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab2, text=" 云端 / 自定义 OpenAI  ")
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
        ttk.Button(r2, text="应用", style="Accent.TButton",
                   command=self.apply_cloud).pack(side="right")
        ttk.Button(r2, text="测一下", style="Ghost.TButton",
                   command=self.test_cloud).pack(side="right", padx=(0, 6))
        ttk.Button(r2, text="清空 Key", style="Ghost.TButton",
                   command=self.clear_key).pack(side="right", padx=(0, 6))

        self.lbl_cloud_hint = ttk.Label(tab2, text="", style="Sub.Card.TLabel",
                                        wraplength=520, justify="left")
        self.lbl_cloud_hint.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 2))
        tab2.bind("<Configure>",
                  lambda e: self.lbl_cloud_hint.configure(wraplength=max(220, e.width - 170)))

        # ---- 语音识别（听谁的耳朵） ----
        tab3 = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab3, text=" 语音识别  ")
        ttk.Label(tab3, text="头显说的话交给谁认字", style="Sub.Card.TLabel").pack(
            anchor="w", pady=(10, 4))
        self.cmb_asr = ttk.Combobox(tab3, values=[], state="readonly", font=FONT_S)
        self.cmb_asr.pack(fill="x")
        r3 = ttk.Frame(tab3, style="Card.TFrame")
        r3.pack(fill="x", pady=(8, 0))
        ttk.Button(r3, text="应用", style="Accent.TButton",
                   command=self.apply_asr).pack(side="right")
        ttk.Button(r3, text="自定义…", style="Ghost.TButton",
                   command=self.custom_asr).pack(side="right", padx=(0, 6))
        self.lbl_asr_hint = ttk.Label(tab3, text="", style="Sub.Card.TLabel",
                                      wraplength=520, justify="left")
        self.lbl_asr_hint.pack(anchor="w", pady=(8, 0))
        tab3.bind("<Configure>",
                  lambda e: self.lbl_asr_hint.configure(wraplength=max(220, e.width - 10)))
        self.asr_map: dict[str, tuple[str, str]] = {}

    def _build_quick(self, parent) -> None:
        card = self._card(parent, "快捷试一下（点一下就等于对它说话）")
        card.grid(row=1, column=0, sticky="new", pady=(12, 0))
        b = card._body  # type: ignore[attr-defined]
        items = [
            ("让它打开记事本", "打开记事本"),
            ("让它截个屏", "截个屏"),
        ]
        for label, cmd in items:
            ttk.Button(b, text=label, style="Ghost.TButton",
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
        card = self._card(parent, "在这儿试一句话（等于对着头显说话）")
        card.grid(row=0, column=0, sticky="nsew")
        b = card._body  # type: ignore[attr-defined]

        out_wrap = tk.Frame(b, bg=CARD)
        out_wrap.pack(fill="both", expand=True)
        self.chat_out = tk.Text(out_wrap, bg="#fbfcfd", fg=TXT, font=FONT_S, wrap="word",
                                relief="flat", highlightthickness=1,
                                highlightbackground=LINE, padx=10, pady=8, height=14, width=30)
        cs = ttk.Scrollbar(out_wrap, orient="vertical", command=self.chat_out.yview)
        self.chat_out.configure(yscrollcommand=cs.set, state="disabled")
        self.chat_out.pack(side="left", fill="both", expand=True)
        cs.pack(side="right", fill="y")

        row = ttk.Frame(b, style="Card.TFrame")
        row.pack(fill="x", pady=(10, 0))
        self.ent = ttk.Entry(row, font=FONT)
        self.ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.ent.bind("<Return>", lambda e: self.send_chat())
        self.btn_send = ttk.Button(row, text="发送", style="Accent.TButton", command=self.send_chat)
        self.btn_send.pack(side="left", padx=(8, 0))

        self._chat_line("系统", "试试「打开记事本」「截个屏」「把 3080Ti 上的微信打开」。")

    def _build_log(self) -> None:
        card = self._card(self.root, "大脑日志")
        card.pack(fill="x", side="bottom", padx=16, pady=(0, 8))
        b = card._body  # type: ignore[attr-defined]
        wrap = tk.Frame(b, bg=CARD)
        wrap.pack(fill="both", expand=True)
        self.log_txt = tk.Text(wrap, bg="#1e2227", fg="#c9d1d9", font=("Consolas", 9),
                               wrap="none", relief="flat", height=7, padx=10, pady=6)
        ls = ttk.Scrollbar(wrap, orient="vertical", command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=ls.set, state="disabled")
        self.log_txt.pack(side="left", fill="both", expand=True)
        ls.pack(side="right", fill="y")

    def _build_footer(self) -> None:
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", side="bottom", padx=16, pady=(0, 12))
        ttk.Button(bar, text="启动大脑", style="Accent.TButton",
                   command=lambda: self.bg(self.start_brain)).pack(side="left")
        ttk.Button(bar, text="重启", style="Ghost.TButton",
                   command=lambda: self.bg(self.restart_brain)).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="停止", style="Ghost.TButton",
                   command=lambda: self.bg(self.stop_brain)).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="重启本机受控端", style="Ghost.TButton",
                   command=lambda: self.bg(self.restart_node)).pack(side="left", padx=(18, 0))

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
        self.chat_out.configure(state="normal")
        self.chat_out.insert("end", f"{who}：{text}\n")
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
                with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-200:]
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
            items, mapping = [], {}
            for host in data.get("hosts") or []:
                if not host.get("ok"):
                    continue
                for m in host.get("models") or []:
                    disp = f"{host['label']} · {m['name']}  ({m.get('size')}G)"
                    items.append(disp)
                    mapping[disp] = (host["base_url"], m["name"])
            self.post(lambda: self._models_ok(items, mapping))
        threading.Thread(target=job, daemon=True).start()

    def _models_ok(self, items: list[str], mapping: dict) -> None:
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
        self.lbl_model_hint.configure(
            text=f"共 {len(items)} 个可用模型。4B 这类小模型工具一多会挑错工具；"
                 f"点「应用」立刻切过去，不用重启。")
        self.set_hint(f"模型列表已就绪（{len(items)} 个）", SUB)

    def _pick(self) -> tuple[str, str] | None:
        disp = self.cmb.get()
        if not disp or disp not in self.model_map:
            self.set_hint("先选一个模型", WARN)
            return None
        return self.model_map[disp]

    # ---- 云端 / 自定义 ----
    def _select_tab(self, idx: int) -> None:
        """切标签页；截图/自测时可用环境变量 WZ_TAB=cloud|asr 强制停在某一页。"""
        force = {"cloud": 1, "asr": 2}.get(os.environ.get("WZ_TAB") or "")
        if force is not None:
            idx = force
        try:
            self.nb.select(idx)
        except Exception:
            pass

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

    def _asr_info_ok(self, info: dict) -> None:
        opts = info.get("options") or []
        labels = []
        self.asr_map = {}
        for o in opts:
            lab = o.get("label") or ""
            labels.append(lab)
            self.asr_map[lab] = (o.get("backend") or "whisper", o.get("model") or "")
        cur = info.get("current") or {}
        self.asr_py = (info.get("defaults") or {}).get("qwen_python") or cur.get("qwen_python") or ""
        cbe = cur.get("backend") or "whisper"
        cmo = cur.get("model") or ""
        tail = ""
        if cur.get("custom"):                       # 现在用的是用户自己文件夹里的模型
            name = os.path.basename(str(cur.get("qwen_dir") or cur.get("model") or "").rstrip("\\/")) or "自定义模型"
            tail = f"自定义：{name}（现在在用）"
            labels = [tail] + labels
            self.asr_map[tail] = (cbe, cmo)
        if labels and list(self.cmb_asr["values"]) != labels:
            self.cmb_asr["values"] = labels
        if tail:
            self.cmb_asr.set(tail)
        else:
            for lab, (be, mo) in self.asr_map.items():
                # whisper 只有一档，选项里不带型号，对不上型号名（small）也要认；千问按 0.6B/1.7B 分档
                if be == cbe and (be == "whisper" or (mo or "") == cmo):
                    self.cmb_asr.set(lab)
                    break
            if not self.cmb_asr.get() and labels:      # 兜底：一个都对不上也不能空着
                self.cmb_asr.set(labels[0])
        if cur:
            self._asr_label(cur)

    def _asr_label(self, cur: dict) -> None:
        """按 /api/state 里的 asr 字段刷新状态文字（3 秒一次，加载进度能看到）。"""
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
            try:
                r = http_json("/api/asr", body, timeout=20)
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
        win.configure(bg=BG)
        win.transient(self.root)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=16)
        frm.pack(fill="both", expand=True)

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
        ttk.Button(frm, text="浏览…", style="Ghost.TButton",
                   command=lambda: self._pick_dir(path_var)).grid(row=3, column=2, padx=(6, 0))

        lbl_py = ttk.Label(frm, text="跑千问的 python（要装了 transformers + qwen-asr）",
                           style="Sub.Card.TLabel")
        ent_py = ttk.Entry(frm, textvariable=py_var, width=58, font=FONT_S)
        btn_py = ttk.Button(frm, text="浏览…", style="Ghost.TButton",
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
        ttk.Button(rowb, text="取消", style="Ghost.TButton",
                   command=win.destroy).pack(side="right")
        btn_ok = ttk.Button(rowb, text="就用这个", style="Accent.TButton")
        btn_ok.pack(side="right", padx=(0, 6))
        ttk.Button(rowb, text="探一下", style="Ghost.TButton",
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
        if port_open():
            self.post(lambda: self.set_hint("大脑本来就在跑", SUB))
            self.post(self.refresh_state)
            return
        py = RUNTIME_PY
        if not os.path.isfile(py):
            self.post(lambda: self.set_hint("找不到 runtime\\Scripts\\python.exe，后台起不来", BAD))
            return
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        err = os.path.join(BRAIN_DIR, "log", "server.err.log")
        with open(LOG_PATH, "ab") as fo, open(err, "ab") as fe:
            p = subprocess.Popen([py, "-u", "server.py"], cwd=BRAIN_DIR,
                                 stdout=fo, stderr=fe, creationflags=CREATE_NO_WINDOW)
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
        self.set_hint("正在重启本机受控端…", WARN)

        def job():
            ps("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*node\\agent.py*' -or "
               "$_.CommandLine -like '*node/agent.py*' -or $_.Name -eq 'wenzhu-node.exe' } | "
               "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
            time.sleep(1)
            if not os.path.isfile(RUNTIME_PY):
                self.post(lambda: self.set_hint("找不到 runtime python", BAD))
                return
            log = os.path.join(NODE_DIR, "node.out.log")
            with open(log, "ab") as fo:
                subprocess.Popen([RUNTIME_PY, "-u", "agent.py", "--brain", f"127.0.0.1:{PORT}",
                                  "--name", "wenzhuhero"],
                                 cwd=NODE_DIR, stdout=fo, stderr=subprocess.STDOUT,
                                 creationflags=CREATE_NO_WINDOW)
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

    def open_web(self) -> None:
        import webbrowser
        webbrowser.open(f"{BASE}/?token={TOKEN}")

    # ---------------------------------------------------------------- #
    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    main()






