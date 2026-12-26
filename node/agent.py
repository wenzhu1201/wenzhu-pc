"""受控端 —— 装到每一台要被控制的 Windows 电脑上。

它不监听端口，只主动连大脑（这样各台机器都不用额外开防火墙入站）。
连上后等大脑下指令，执行完把结果回传。

用法：
    python agent.py                 # 自动发现大脑 / 读 config.json
    python agent.py --brain 192.168.31.160
    python agent.py --name 主力机
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
CFG_PATH = HERE / "config.json"

DEFAULT_CFG = {"token": "wenzhu-lan-8770", "brain": "", "name": "", "port": 8770}


def load_cfg() -> dict:
    cfg = dict(DEFAULT_CFG)
    if CFG_PATH.is_file():
        try:
            cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
        except Exception as exc:
            print(f"[cfg] {exc}，用默认值")
    return cfg


CFG = load_cfg()


def log(*a) -> None:
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# --------------------------------------------------------------------------- #
# Win32 小工具
# --------------------------------------------------------------------------- #
user32 = ctypes.WinDLL("user32", use_last_error=True)

ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
INPUT_KEYBOARD = 1

VK = {
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2,
    "media_play": 0xB3, "vol_mute": 0xAD, "vol_down": 0xAE, "vol_up": 0xAF,
}


def _send_inputs(inputs: list[INPUT]) -> None:
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    user32.SendInput(n, arr, ctypes.sizeof(INPUT))


def _key_event(vk: int, up: bool = False) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if up else 0,
                      time=0, dwExtraInfo=None)
    return i


def type_unicode(text: str) -> None:
    """用 KEYEVENTF_UNICODE 直接打字符，中文也不会变成问号，且不污染剪贴板。"""
    batch: list[INPUT] = []
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:                                      # BMP 外的字拆成代理对
            code -= 0x10000
            codes = [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]
        else:
            codes = [code]
        for c in codes:
            d = INPUT(type=INPUT_KEYBOARD)
            d.ki = KEYBDINPUT(wVk=0, wScan=c, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=None)
            u = INPUT(type=INPUT_KEYBOARD)
            u.ki = KEYBDINPUT(wVk=0, wScan=c, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                              time=0, dwExtraInfo=None)
            batch += [d, u]
        if len(batch) >= 64:
            _send_inputs(batch)
            batch = []
            time.sleep(0.004)
    if batch:
        _send_inputs(batch)


def press_vk(vk: int, times: int = 1, gap: float = 0.05) -> None:
    for _ in range(max(1, times)):
        _send_inputs([_key_event(vk), _key_event(vk, True)])
        time.sleep(gap)


def list_windows() -> list[dict]:
    out: list[dict] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        out.append({"hwnd": int(hwnd), "title": buf.value, "pid": int(pid.value)})
        return True

    user32.EnumWindows(cb, 0)
    try:
        import psutil
        for w in out:
            try:
                w["exe"] = psutil.Process(w["pid"]).name()
            except Exception:
                w["exe"] = ""
    except Exception:
        pass
    return out


def foreground_title() -> str:
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def find_window(keyword: str) -> int | None:
    kw = (keyword or "").lower()
    for w in list_windows():
        if kw and kw in w["title"].lower():
            return w["hwnd"]
    return None


# --------------------------------------------------------------------------- #
# 寄存器（每台机器固定）
# --------------------------------------------------------------------------- #
def machine_id() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as k:
            guid = winreg.QueryValueEx(k, "MachineGuid")[0]
        return "pc-" + guid.replace("-", "")[:10]
    except Exception:
        return "pc-" + uuid.uuid3(uuid.NAMESPACE_DNS, socket.gethostname()).hex[:10]


def screen_size() -> list[int]:
    try:
        import mss
        with mss.mss() as s:
            m = s.monitors[1]
            return [m["width"], m["height"]]
    except Exception:
        return [user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)]


def my_ip(brain_host: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((brain_host, 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = ""
    finally:
        s.close()
    if ip.startswith("127."):                 # 连的是本机回环时，报真实局域网地址
        s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s2.connect(("8.8.8.8", 80))
            ip = s2.getsockname()[0]
        except Exception:
            pass
        finally:
            s2.close()
    return ip


# --------------------------------------------------------------------------- #
# 命令实现
# --------------------------------------------------------------------------- #
def cmd_ping(_a: dict) -> dict:
    return {"pong": True, "host": socket.gethostname()}


def cmd_shell(a: dict) -> dict:
    cmd = a.get("command", "")
    timeout = float(a.get("timeout_s") or 30)
    wrapped = ("$ProgressPreference='SilentlyContinue';"
               "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
               "$OutputEncoding=[Text.Encoding]::UTF8;" + cmd)
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", wrapped],
                           capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = p.stdout.decode("utf-8", "replace").strip()
        err = p.stderr.decode("utf-8", "replace").strip()
        return {"code": p.returncode, "stdout": out[-4000:], "stderr": err[-1500:]}
    except subprocess.TimeoutExpired:
        return {"code": -1, "error": f"超过 {timeout:.0f} 秒没跑完"}


APPS: dict[str, list[str]] = {
    "word": ["wps", "winword", "WPS Office"],
    "文档": ["wps", "winword"],
    "文字": ["wps", "winword"],
    "excel": ["et", "excel"],
    "表格": ["et", "excel"],
    "ppt": ["wpp", "powerpnt"],
    "演示": ["wpp", "powerpnt"],
    "幻灯片": ["wpp", "powerpnt"],
    "pdf": ["wpspdf"],
    "浏览器": ["msedge", "chrome", "firefox"],
    "browser": ["msedge", "chrome", "firefox"],
    "网页": ["msedge", "chrome", "firefox"],
    "edge": ["msedge", "chrome"],
    "msedge": ["msedge", "chrome"],
    "chrome": ["msedge", "chrome"],
    "谷歌": ["msedge", "chrome"],
    "firefox": ["firefox", "msedge"],
    "记事本": ["notepad"],
    "计算器": ["calc"],
    "画图": ["mspaint"],
    "资源管理器": ["explorer"],
    "我的电脑": ["explorer", "shell:MyComputerFolder"],
    "微信": ["WeChat", "Weixin"],
    "qq": ["QQ"],
}

_COMMON_DIRS = [
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\Program Files\Microsoft Office\root\Office16",
    r"C:\Program Files (x86)\Microsoft Office\root\Office16",
    r"C:\Program Files\WPS Office",
]


def _which(name: str) -> str:
    """在 PATH / Office、WPS、浏览器安装路径里找一个可执行文件。"""
    if not name:
        return ""
    if os.path.sep in name or name.lower().endswith(".exe"):
        if os.path.exists(name):
            return name
        name = os.path.basename(name)
    exe = name if name.lower().endswith(".exe") else name + ".exe"
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, exe)
        if os.path.exists(p):
            return p
    cands = []
    for d in _COMMON_DIRS:
        cands.append(os.path.join(d, exe))
    # 浏览器这类装在 Program Files\<厂商>\<产品>\Application 下面的，逐层探一层
    for base in (r"C:\Program Files", r"C:\Program Files (x86)",
                 os.environ.get("LOCALAPPDATA", "") + r"\Programs"):
        if not base or not os.path.isdir(base):
            continue
        cands.append(os.path.join(base, exe))
        try:
            for vendor in os.listdir(base):
                vd = os.path.join(base, vendor)
                if not os.path.isdir(vd):
                    continue
                for sub in ("Application", "Bin", "bin"):
                    cands.append(os.path.join(vd, sub, exe))
                try:
                    for prod in os.listdir(vd)[:40]:
                        pd = os.path.join(vd, prod)
                        if os.path.isdir(pd):
                            cands.append(os.path.join(pd, "Application", exe))
                except OSError:
                    pass
        except OSError:
            pass
    # 注册表里登记的安装路径（App Paths 最权威）
    try:
        import winreg
        key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, key) as k:
                    p = winreg.QueryValue(k, None)
                    if p and os.path.exists(p):
                        return p
            except OSError:
                pass
    except Exception:
        pass
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        wps = os.path.join(local, "Kingsoft", "WPS Office")
        if os.path.isdir(wps):
            for ver in sorted(os.listdir(wps), reverse=True):
                cands.append(os.path.join(wps, ver, "office6", exe))
    for p in cands:
        if p and os.path.exists(p):
            return p
    return ""


def cmd_open(a: dict) -> dict:
    target = (a.get("target") or "").strip()
    if not target:
        return {"error": "target 为空"}

    # 网址、已有路径、文件夹：交给系统默认程序
    low = target.lower()
    if low.startswith(("http://", "https://", "shell:", "www.")) or os.path.exists(target):
        try:
            os.startfile(target)          # noqa: S606  这是受控端，本来就是替人开东西
            # 浏览器/资源管理器不会自己抢前台，顺手把落点窗口拽到最前
            pick = (["msedge.exe", "chrome.exe", "firefox.exe"]
                    if low.startswith(("http", "www", "shell")) else ["explorer.exe"])
            live = {(w.get("exe") or "").lower() for w in list_windows()}
            for nm in pick:
                if nm in live:
                    t = bring_to_front_exe(nm, wait=2.0)
                    if t:
                        return {"launched": target, "ok": True, "how": "系统默认程序",
                                "front": True, "window": t}
            return {"launched": target, "ok": True, "how": "系统默认程序"}
        except Exception as exc:
            return {"ok": False, "error": f"打不开 {target}：{exc}"}

    # 程序名：先按别名表找，再按名字找
    tried: list[str] = []
    keys = [target.lower().strip(), os.path.splitext(target.lower().strip())[0]]
    names: list[str] = []
    for k in keys:
        if k in APPS:
            names.extend(APPS[k])
    names.append(os.path.splitext(target)[0])

    for name in names:
        exe = _which(name)
        if not exe:
            tried.append(name)
            continue
        try:
            subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)
        except Exception as exc:
            return {"ok": False, "error": f"启动 {exe} 失败：{exc}", "tried": tried + [name]}
        # 给 GUI 一点起来的时间，再确认它真的出来了
        fg0 = user32.GetForegroundWindow()
        pname = os.path.basename(exe).lower()
        deadline = time.time() + 6.0
        while time.time() < deadline:
            time.sleep(0.4)
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {os.path.basename(exe)}"],
                                 capture_output=True, text=True, timeout=8)
            alive = pname in (out.stdout or "").lower()
            fg1 = user32.GetForegroundWindow()
            # 商店应用（计算器、设置这类）进程名跟 exe 对不上，用「前台换人了」当出来的证据
            if alive or (fg1 and fg1 != fg0):
                # 光起来不够：还得把窗口拽到最前面，不然它会被压在其他窗口后头
                title = bring_to_front_exe(os.path.basename(exe)) if alive else ""
                if not title and fg1 and fg1 != fg0:
                    buf = ctypes.create_unicode_buffer(512)
                    user32.GetWindowTextW(fg1, buf, 512)
                    title = buf.value
                return {"launched": exe, "ok": True, "exe": exe, "how": "已确认进程在跑",
                        "front": bool(title), "window": title}
        return {"ok": False, "launched": exe, "error": f"{os.path.basename(exe)} 启动了但进程没起来",
                "exe": exe}

    return {"ok": False,
            "error": f"这台机器上找不到「{target}」对应的程序（本机没装 Word，只有 WPS）",
            "tried": tried}


def cmd_screenshot(a: dict) -> dict:
    import mss
    from PIL import Image
    monitor = int(a.get("monitor") or 1)
    with mss.mss() as s:
        mon = s.monitors[monitor] if monitor < len(s.monitors) else s.monitors[1]
        shot = s.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        img.thumbnail((1600, 1600))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=72)
    data = buf.getvalue()
    return {"jpeg_base64": base64.b64encode(data).decode(),
            "size": [shot.size[0], shot.size[1]],
            "kb": len(data) // 1024}


def cmd_mouse(a: dict) -> dict:
    import pyautogui
    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0
    act = a.get("action")
    x, y = a.get("x"), a.get("y")
    if act == "move":
        pyautogui.moveTo(x, y, duration=0.15)
    elif act == "click":
        pyautogui.click(int(x), int(y))
    elif act == "double":
        pyautogui.doubleClick(int(x), int(y))
    elif act == "right":
        pyautogui.rightClick(int(x), int(y))
    elif act == "scroll":
        if x is not None:
            pyautogui.moveTo(int(x), int(y), duration=0.1)
        pyautogui.scroll(int(a.get("amount") or -3) * -1)   # 正数=向下
    elif act == "drag":
        pyautogui.moveTo(int(x), int(y), duration=0.2)
        pyautogui.dragTo(int(a.get("x2") or x), int(a.get("y2") or y), duration=0.5, button="left")
    else:
        return {"error": f"未知 action {act}"}
    return {"done": act, "pos": list(pyautogui.position())}


def cmd_type(a: dict) -> dict:
    text = a.get("text") or ""
    type_unicode(text)
    return {"typed": len(text)}


def cmd_key(a: dict) -> dict:
    import pyautogui
    pyautogui.FAILSAFE = False
    keys = [k.strip().lower() for k in (a.get("keys") or "").replace(" ", "").split("+") if k.strip()]
    alias = {"win": "winleft", "windows": "winleft", "control": "ctrl", "escape": "esc",
             "return": "enter", "del": "delete", "向上": "up", "向下": "down"}
    keys = [alias.get(k, k) for k in keys]
    if not keys:
        return {"error": "keys 为空"}
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)
    return {"sent": "+".join(keys)}


def _endpoint_volume():
    try:
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().EndpointVolume
    except Exception:
        return None


def cmd_media(a: dict) -> dict:
    act = (a.get("action") or "").lower()
    if act == "set_volume":
        level = max(0, min(100, int(a.get("level") or 50)))
        vol = _endpoint_volume()
        if vol:
            vol.SetMasterVolumeLevelScalar(level / 100.0, None)
            return {"volume": level}
        press_vk(VK["vol_up"], 50, 0.005)
        press_vk(VK["vol_down"], 100 - level, 0.005)
        return {"volume": level, "approx": True}
    if act == "mute":
        press_vk(VK["vol_mute"])
        return {"muted": "toggle"}
    table = {"play_pause": "media_play", "next": "media_next", "prev": "media_prev",
             "stop": "media_stop", "vol_up": "vol_up", "vol_down": "vol_down"}
    key = table.get(act)
    if not key:
        return {"error": f"未知 action {act}"}
    press_vk(VK[key])
    return {"done": act}


def cmd_power(a: dict) -> dict:
    act = (a.get("action") or "").lower()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if act == "lock":
        user32.LockWorkStation()
        return {"done": "locked"}
    if act == "sleep":
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                         creationflags=flags)
        return {"done": "sleeping"}
    table = {"shutdown": ["shutdown", "/s", "/f", "/t", "5"],
             "restart": ["shutdown", "/r", "/f", "/t", "5"],
             "logoff": ["shutdown", "/l"]}
    if act not in table:
        return {"error": f"未知 action {act}"}
    subprocess.Popen(table[act], creationflags=flags)
    return {"done": act, "note": "5 秒后执行，可用 shutdown /a 取消" if act != "logoff" else ""}


def cmd_windows(_a: dict) -> dict:
    ws = list_windows()
    fg = foreground_title()
    return {"foreground": fg,
            "windows": [{"title": w["title"], "exe": w.get("exe", "")} for w in ws[:40]]}


def _force_foreground(hwnd: int) -> bool:
    """把窗口真正拽到最前。Windows 默认不许后台进程抢前台，这里临时把输入队列挂到前台线程上绕过。"""
    kernel32 = ctypes.windll.kernel32
    try:
        user32.ShowWindow(hwnd, 9)          # SW_RESTORE：最小化的还原
    except Exception:
        pass
    fg = user32.GetForegroundWindow()
    tid_fg = user32.GetWindowThreadProcessId(fg, None)
    tid_me = kernel32.GetCurrentThreadId()
    attached = False
    if tid_fg and tid_me and tid_fg != tid_me:
        try:
            attached = bool(user32.AttachThreadInput(tid_me, tid_fg, True))
        except Exception:
            attached = False
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    finally:
        if attached:
            try:
                user32.AttachThreadInput(tid_me, tid_fg, False)
            except Exception:
                pass
    if user32.GetForegroundWindow() != hwnd:
        try:
            user32.SwitchToThisWindow(hwnd, True)      # 前台锁还在时的兜底
        except Exception:
            pass
    return user32.GetForegroundWindow() == hwnd


def bring_to_front_exe(exe_name: str, wait: float = 4.0, title_hint: str = "") -> str:
    """刚打开的程序把它的窗口提到最前，返回窗口标题（没找到返回空串）。"""
    want = (exe_name or "").lower().strip()
    if not want:
        return ""
    end = time.time() + wait
    while time.time() < end:
        hits = [w for w in list_windows() if (w.get("exe") or "").lower() == want]
        if title_hint:
            prefer = [w for w in hits if title_hint.lower() in (w.get("title") or "").lower()]
            hits = prefer or hits
        for w in hits:
            if _force_foreground(w["hwnd"]):
                return w.get("title") or ""
        time.sleep(0.3)
    return ""


def cmd_focus(a: dict) -> dict:
    hwnd = find_window(a.get("title", ""))
    if not hwnd:
        return {"error": "没找到这个窗口"}
    ok = _force_foreground(hwnd)
    return {"focused": a.get("title"), "front": ok}


def cmd_close_window(a: dict) -> dict:
    hwnd = find_window(a.get("title", ""))
    if not hwnd:
        return {"error": "没找到这个窗口"}
    WM_CLOSE = 0x0010
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return {"closed": a.get("title")}


def cmd_clipboard(a: dict) -> dict:
    import pyperclip
    if a.get("action") == "set":
        pyperclip.copy(a.get("text") or "")
        return {"set": True, "len": len(a.get("text") or "")}
    return {"text": pyperclip.paste()[:4000]}


def cmd_info(_a: dict) -> dict:
    import psutil
    cpu = psutil.cpu_percent(interval=0.3)
    mem = psutil.virtual_memory()
    disks = []
    for p in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(p.mountpoint)
            disks.append({"drive": p.device, "free_gb": round(u.free / 2**30, 1),
                          "total_gb": round(u.total / 2**30, 1)})
        except Exception:
            pass
    return {"host": socket.gethostname(), "cpu_percent": cpu,
            "mem_percent": mem.percent,
            "mem_used_gb": round(mem.used / 2**30, 1), "mem_total_gb": round(mem.total / 2**30, 1),
            "disks": disks, "uptime_h": round((time.time() - psutil.boot_time()) / 3600, 1)}


def cmd_file_list(a: dict) -> dict:
    path = a.get("path") or "."
    path = path.replace("\\\\", "\\")
    items = []
    try:
        with os.scandir(path) as it:
            for i, e in enumerate(it):
                if i >= 200:
                    break
                try:
                    items.append({"name": e.name, "dir": e.is_dir(),
                                  "size": 0 if e.is_dir() else e.stat().st_size})
                except Exception:
                    pass
    except Exception as exc:
        return {"error": f"{exc}"}
    return {"path": path, "items": items}


# -------------------------- 实时桌面（DXGI 抓屏） --------------------------- #
# DXGI 只在画面变化时吐出帧，所以必须缓存最后一帧，静态画面时才不会是黑的。
_CAM = None
_CAM_LAST = None
_CAM_FAIL = ""


def _cam_get():
    global _CAM, _CAM_FAIL
    if _CAM is not None or _CAM_FAIL:
        return _CAM
    try:
        import dxcam
        cam = dxcam.create(output_color="BGR")
        cam.start(target_fps=30, video_mode=True)
        _CAM = cam
        log("[frame] DXGI 抓屏启动")
    except Exception as exc:
        _CAM_FAIL = str(exc)
        log(f"[frame] DXGI 不可用，退回 mss：{exc}")
    return _CAM


def _encode(arr, w: int, q: int) -> bytes:
    """4K BGR -> 宽 w 的 JPEG。有 cv2 就用 cv2（4K→720p 只要几毫秒），没有就退回 PIL。"""
    try:
        import cv2
        h = max(2, round(arr.shape[0] * w / arr.shape[1] / 2) * 2)
        small = cv2.resize(arr, (w, h), interpolation=cv2.INTER_AREA) if arr.shape[1] != w else arr
        ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        if ok:
            return buf.tobytes()
    except Exception as exc:
        log(f"[frame] cv2 编码失败，退回 PIL：{exc}")
    from PIL import Image
    img = Image.fromarray(arr[:, :, ::-1])
    step = max(1, round(img.width / w))
    if step > 1:
        img = img.reduce(step)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=q)
    return buf.getvalue()


def cmd_frame(a: dict) -> dict:
    """取一帧桌面缩成宽 w 的 JPEG。screenshot 慢（130ms），这个是给实时桌面用的。"""
    global _CAM_LAST
    w = int(a.get("w") or 1280)
    q = int(a.get("q") or 60)
    cam = _cam_get()
    arr = None
    if cam is not None:
        try:
            arr = cam.grab()          # 画面没变时返回 None，不阻塞
        except Exception:
            arr = None
        if arr is not None:
            _CAM_LAST = arr
        else:
            arr = _CAM_LAST
    if arr is None:
        return cmd_screenshot({"monitor": a.get("monitor") or 1})
    data = _encode(arr, w, q)
    return {"jpeg_base64": base64.b64encode(data).decode(),
            "w": w, "h": round(arr.shape[0] * w / arr.shape[1]), "kb": len(data) // 1024}


def cmd_ui(a: dict) -> dict:
    """用 Windows UIAutomation 精确列控件 / 按名字点控件。
    模型看不见屏幕，靠坐标点必然点偏；这里让它先 list 拿到真实控件名和中心点，再 click。"""
    act = (a.get("action") or "list").strip().lower()
    if act not in ("list", "click"):
        return {"ok": False, "error": "action 只能是 list 或 click"}
    ps1 = pathlib.Path(__file__).with_name("uia.ps1")
    if not ps1.exists():
        return {"ok": False, "error": f"缺少 {ps1}"}
    shell = None
    for cand in (r"C:\Program Files\PowerShell\7\pwsh.exe",
                 r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"):
        if os.path.exists(cand):
            shell = cand
            break
    if not shell:
        shell = "powershell"
    args = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), "-Action", act]
    if a.get("name"):
        args += ["-Name", str(a["name"])]
    if a.get("type"):
        args += ["-Type", str(a["type"])]
    if a.get("window"):
        args += ["-Window", str(a["window"])]
    args += ["-Max", str(int(a.get("max") or 40))]
    try:
        p = subprocess.run(args, capture_output=True,
                           timeout=float(a.get("timeout_s") or 25),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "UIA 超时（界面可能正忙）"}
    out = p.stdout.decode("utf-8", "replace").strip()
    try:
        return json.loads(out)
    except Exception:
        err = (out or p.stderr.decode("utf-8", "replace")).strip()
        return {"ok": False, "error": ("UIA 没返回 JSON：" + err[:400]) if err else "UIA 没输出"}


HANDLERS = {
    "ping": cmd_ping, "shell": cmd_shell, "open": cmd_open, "screenshot": cmd_screenshot,
    "mouse": cmd_mouse, "type": cmd_type, "key": cmd_key, "media": cmd_media,
    "power": cmd_power, "windows": cmd_windows, "focus": cmd_focus,
    "close_window": cmd_close_window, "clipboard": cmd_clipboard, "info": cmd_info,
    "file_list": cmd_file_list, "frame": cmd_frame, "ui": cmd_ui,
}


# --------------------------------------------------------------------------- #
# 与大脑的连接
# --------------------------------------------------------------------------- #
def discover(timeout: float = 6.0) -> str | None:
    """听大脑的 UDP 广播，拿到 IP。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", int(CFG.get("beacon_port") or 8771)))
    except Exception as exc:
        print(f"[discover] 绑定广播端口失败：{exc}")
        return None
    s.settimeout(timeout)
    end = time.time() + timeout
    while time.time() < end:
        try:
            data, addr = s.recvfrom(1024)
            info = json.loads(data.decode("utf-8", "replace"))
            if info.get("magic") == "LANAGENT":
                print(f"[discover] 找到大脑 {addr[0]}:{info.get('port')}")
                return f"{addr[0]}:{info.get('port')}"
        except socket.timeout:
            break
        except Exception:
            continue
    s.close()
    return None


async def run(brain: str) -> None:
    import websockets
    host = brain.split(":")[0]
    nid = machine_id()
    name = (CFG.get("name") or socket.gethostname()).strip()

    async with websockets.connect(f"ws://{brain}/ws/node", max_size=32 * 1024 * 1024,
                                  ping_interval=20, ping_timeout=20) as ws:
        await ws.send(json.dumps({
            "type": "register", "token": CFG["token"],
            "node": {"id": nid, "host": socket.gethostname(), "alias": name,
                     "os": f"Windows {sys.getwindowsversion().major}",
                     "user": os.environ.get("USERNAME", ""), "ip": my_ip(host),
                     "screen": screen_size(), "version": "1.0"},
        }, ensure_ascii=False))
        hello = json.loads(await ws.recv())
        if hello.get("type") != "welcome":
            log(f"大脑拒绝了连接：{hello}")
            return
        log(f"已连上大脑 {brain}，我这台叫「{hello.get('name') or name}」")

        stop = asyncio.Event()

        async def heartbeat():
            while not stop.is_set():
                try:
                    await ws.send(json.dumps({"type": "hb", "info": {
                        "screen": screen_size(),
                        "window_titles": [w["title"] for w in list_windows()][:8]}}))
                except Exception:
                    break
                await asyncio.sleep(20)

        hb = asyncio.create_task(heartbeat())
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") != "cmd":
                    continue
                name_cmd = msg.get("name")
                rid = msg.get("id")
                fn = HANDLERS.get(name_cmd)
                log("←", name_cmd, json.dumps(msg.get("args") or {}, ensure_ascii=False)[:120])
                if not fn:
                    await ws.send(json.dumps({"type": "result", "id": rid, "ok": False,
                                              "error": f"不支持 {name_cmd}"}))
                    continue
                try:
                    data = await asyncio.to_thread(fn, msg.get("args") or {})
                    ok = not (isinstance(data, dict) and data.get("error"))
                except Exception as exc:
                    data = {"error": f"{type(exc).__name__}: {exc}"}
                    ok = False
                payload = {"type": "result", "id": rid, "ok": ok,
                           "data": data if ok else None,
                           "error": None if ok else (data or {}).get("error")}
                await ws.send(json.dumps(payload, ensure_ascii=False))
        finally:
            stop.set()
            hb.cancel()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brain", help="大脑地址，如 192.168.31.160:8770；不填就自动发现")
    ap.add_argument("--name", help="这台电脑在对话里叫什么，如 主力机")
    args = ap.parse_args()
    if args.name:
        CFG["name"] = args.name
    brain = args.brain or CFG.get("brain") or ""
    if not brain:
        brain = discover() or ""
    if not brain:
        print("没找到大脑。要么先启动 server.py，要么用 --brain 指定 IP。")
        return
    if ":" not in brain:
        brain += f":{CFG.get('port') or 8770}"
    while True:
        try:
            await run(brain)
        except Exception as exc:
            log(f"连接断开：{type(exc).__name__}: {exc}")
        log("3 秒后重连…")
        await asyncio.sleep(3)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
