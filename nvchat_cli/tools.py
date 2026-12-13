import base64
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from .config import SCREENS_DIR
from .deps import find_moli_bin

SESSION_DIR = Path("/tmp/nvchat_sessions")
IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache"}

READ_ONLY_TOOLS = {
    "read_file",
    "list_files",
    "grep_search",
    "web_search",
    "web_fetch",
    "screen_info",
    "screen_analyze",
    "screen_ocr",
    "system_info",
}

KEYSYM_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pagedown": "Next",
    "win": "Super_L",
    "super": "Super_L",
    "cmd": "Super_L",
    "meta": "Super_L",
}


def _get_pyautogui():
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.03
        return pyautogui
    except Exception:
        return None


def _get_pynput():
    try:
        from pynput import keyboard as pynput_kb
        from pynput import mouse as pynput_mouse
        return pynput_mouse, pynput_kb
    except Exception:
        return None, None


def _get_cv2():
    try:
        import cv2
        import numpy as np
        return cv2, np
    except Exception:
        return None, None


def _get_mss():
    try:
        import mss
        return mss
    except Exception:
        return None


def _get_pyperclip():
    try:
        import pyperclip
        return pyperclip
    except Exception:
        return None


def _get_psutil():
    try:
        import psutil
        return psutil
    except Exception:
        return None


def _normalize_hotkey_xdotool(combo: str) -> str:
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    mapped = []
    for p in parts:
        low = p.lower()
        if low in ("ctrl", "control"):
            mapped.append("ctrl")
        elif low == "alt":
            mapped.append("alt")
        elif low == "shift":
            mapped.append("shift")
        elif low in ("super", "win", "cmd", "meta"):
            mapped.append("super")
        else:
            mapped.append(KEYSYM_ALIASES.get(low, p))
    return "+".join(mapped)


def _map_pynput_key(key_name: str, kb_mod):
    low = key_name.strip().lower()
    special = {
        "enter": kb_mod.Key.enter,
        "return": kb_mod.Key.enter,
        "esc": kb_mod.Key.esc,
        "escape": kb_mod.Key.esc,
        "tab": kb_mod.Key.tab,
        "space": kb_mod.Key.space,
        "backspace": kb_mod.Key.backspace,
        "delete": kb_mod.Key.delete,
        "del": kb_mod.Key.delete,
        "up": kb_mod.Key.up,
        "down": kb_mod.Key.down,
        "left": kb_mod.Key.left,
        "right": kb_mod.Key.right,
        "home": kb_mod.Key.home,
        "end": kb_mod.Key.end,
        "pageup": kb_mod.Key.page_up,
        "pagedown": kb_mod.Key.page_down,
        "ctrl": kb_mod.Key.ctrl,
        "control": kb_mod.Key.ctrl,
        "ctrl_l": kb_mod.Key.ctrl_l,
        "alt": kb_mod.Key.alt,
        "alt_l": kb_mod.Key.alt_l,
        "shift": kb_mod.Key.shift,
        "shift_l": kb_mod.Key.shift_l,
        "super": kb_mod.Key.cmd,
        "super_l": kb_mod.Key.cmd,
        "win": kb_mod.Key.cmd,
        "cmd": kb_mod.Key.cmd,
        "capslock": kb_mod.Key.caps_lock,
    }
    if low in special:
        return special[low]
    for i in range(1, 13):
        if low == f"f{i}":
            return getattr(kb_mod.Key, f"f{i}")
    if len(key_name) == 1:
        return key_name
    return getattr(kb_mod.Key, low, key_name)


def _image_dimensions(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return w, h
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return w, h
            if i + 4 >= len(data):
                break
            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            i += 2 + max(seg_len, 2)
    return 0, 0


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._cur_href: str | None = None
        self._cur_link_txt: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")
        elif tag == "a":
            href = dict(attrs).get("href")
            if href and href.startswith(("http://", "https://")):
                self._cur_href = href
                self._cur_link_txt = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg") and self._skip > 0:
            self._skip -= 1
        elif tag == "a" and self._cur_href:
            label = " ".join("".join(self._cur_link_txt).split())
            if label:
                self.links.append((label[:80], self._cur_href))
            self._cur_href = None
            self._cur_link_txt = []

    def handle_data(self, data: str) -> None:
        if self._skip > 0:
            return
        self.parts.append(data)
        if self._cur_href is not None:
            self._cur_link_txt.append(data)

    def get_text(self) -> str:
        raw = "".join(self.parts)
        lines = [" ".join(ln.split()) for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


class _DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict] = []
        self._in_title = False
        self._in_snippet = False
        self._cur: dict = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_d = dict(attrs)
        cls = attr_d.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._cur = {"title": "", "url": attr_d.get("href", ""), "snippet": ""}
        elif "result__snippet" in cls:
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
        elif self._in_snippet and tag in ("a", "div", "td", "span"):
            self._in_snippet = False
            if self._cur.get("title"):
                self.results.append(self._cur)
                self._cur = {}

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._cur["title"] += data
        elif self._in_snippet:
            self._cur["snippet"] += data


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "screen_info",
            "description": "Get desktop resolution, current cursor (x, y) position, active window title, open windows list, and active GUI/OCR/browser backends.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_capture",
            "description": "Fast desktop screenshot via mss. Supports optional OpenCV coordinate grid overlay and region cropping/zooming.",
            "parameters": {
                "type": "object",
                "properties": {
                    "active_window_only": {"type": "boolean"},
                    "grid": {"type": "boolean", "description": "Overlay labeled 200px coordinate grid via OpenCV."},
                    "region": {"type": "array", "items": {"type": "integer"}, "description": "[x, y, width, height] region to zoom/crop."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_ocr",
            "description": "Locally read all visible text on the screen using RapidOCR and return every text line with exact clickable center (x, y) pixel coordinates. Works even without VLM image APIs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional substring to filter/highlight matching UI text."},
                    "region": {"type": "array", "items": {"type": "integer"}, "description": "Optional [x, y, width, height] crop region."},
                    "min_score": {"type": "number", "description": "Confidence threshold 0.0-1.0 (default 0.5)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_analyze",
            "description": "Use OpenCV on the desktop screen to detect UI element bounding boxes ('detect_ui'), find a template image ('find_template'), or detect changed screen regions ('diff').",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["detect_ui", "find_template", "diff"]},
                    "template_path": {"type": "string"},
                    "threshold": {"type": "number"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mouse_control",
            "description": "Control the mouse cursor smoothly using PyAutoGUI + pynput.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["move", "move_rel", "click", "double_click", "right_click", "middle_click", "mouse_down", "mouse_up", "drag", "scroll"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "dx": {"type": "integer"},
                    "dy": {"type": "integer"},
                    "to_x": {"type": "integer"},
                    "to_y": {"type": "integer"},
                    "duration": {"type": "number"},
                    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                    "amount": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "keyboard_control",
            "description": "Control keyboard via pynput + PyAutoGUI (type UTF-8 text, hotkeys like 'ctrl+c' or 'alt+Tab', key_down/key_up/hold).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["type", "key", "key_down", "key_up", "hold"]},
                    "text": {"type": "string"},
                    "keys": {"type": "string"},
                    "delay_ms": {"type": "integer"},
                    "duration": {"type": "number"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clipboard",
            "description": "Read or write the system clipboard using pyperclip, or paste text directly into the active window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "paste"]},
                    "text": {"type": "string", "description": "Text to copy or paste (for write/paste)."},
                    "terminal_paste": {"type": "boolean", "description": "Use Ctrl+Shift+V instead of Ctrl+V when pasting into a terminal."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_info",
            "description": "Get live laptop/desktop telemetry via psutil: battery %, charging status, CPU %, RAM, disk usage, temperatures, and top processes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "top_processes": {"type": "integer", "description": "Number of top processes to list (default 8)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Fetch and render any webpage using Moli (Rust V8 headless browser). Returns clean Markdown, semantic DOM tree, HTML, or a headless webpage screenshot.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Webpage URL to fetch."},
                    "format": {
                        "type": "string",
                        "enum": ["markdown", "semantic_tree", "html", "screenshot"],
                    },
                    "wait_selector": {"type": "string", "description": "Optional CSS selector to wait for."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web (DuckDuckGo + Moli fallback) and return titles, URLs, and snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "moli_server",
            "description": "Start, stop, or inspect the Moli headless browser automation server (CDP + WebDriver Classic + WebDriver BiDi).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["start", "stop", "status"]},
                    "port": {"type": "integer"},
                    "layout": {"type": "boolean"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_open",
            "description": "Open a URL visually in the user's desktop browser.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Execute a shell command in the current working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout": {"type": "integer"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_terminal",
            "description": "Open a new visible desktop terminal window, optionally running a command.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "cwd": {"type": "string"},
                    "keep_open": {"type": "boolean"},
                    "title": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_session",
            "description": "Manage persistent background shell sessions (tmux or background logs).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["start", "send", "read", "list", "kill"]},
                    "session_id": {"type": "string"},
                    "command": {"type": "string"},
                    "lines": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a local file with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace an exact unique substring in a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories under a path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_depth": {"type": "integer"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Search for a regex or text pattern across files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
    },
]


class ToolExecutor:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self._bg_procs: dict[str, dict] = {}
        self._moli_proc: subprocess.Popen | None = None
        self._moli_port: int = 9222
        self._ocr_engine = None
        self.pending_image: dict | None = None
        self.prev_screen_path: Path | None = None
        self.last_screen_path: Path | None = None
        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        SCREENS_DIR.mkdir(parents=True, exist_ok=True)

    def _resolve(self, p: str) -> Path:
        path = Path(p).expanduser()
        return path if path.is_absolute() else (self.cwd / path).resolve()

    def execute(self, name: str, args: dict) -> tuple[bool, str, str]:
        self.pending_image = None
        try:
            fn = getattr(self, f"_tool_{name}", None)
            if not fn:
                return False, f"Unknown tool: {name}", f"Error: unknown tool '{name}'"
            return fn(args)
        except Exception as e:
            return False, f"{type(e).__name__}: {e}", f"Tool error ({name}): {e}"

    def _desktop_metrics(self) -> dict:
        info = {"resolution": "unknown", "cursor": "unknown", "active_window": "unknown", "windows": ""}
        mss_mod = _get_mss()
        if mss_mod:
            try:
                with mss_mod.mss() as sct:
                    mon = sct.monitors[0]
                    info["resolution"] = f"{mon['width']}x{mon['height']}"
            except Exception:
                pass
        pag = _get_pyautogui()
        pynput_mouse, _ = _get_pynput()
        if info["resolution"] == "unknown" and pag:
            try:
                sz = pag.size()
                info["resolution"] = f"{sz.width}x{sz.height}"
            except Exception:
                pass
        if pynput_mouse:
            try:
                pos = pynput_mouse.Controller().position
                info["cursor"] = f"x:{int(pos[0])} y:{int(pos[1])}"
            except Exception:
                pass

        if shutil.which("xdotool"):
            if info["resolution"] == "unknown":
                g = subprocess.run(["xdotool", "getdisplaygeometry"], capture_output=True, text=True)
                if g.returncode == 0 and len(g.stdout.strip().split()) == 2:
                    p = g.stdout.strip().split()
                    info["resolution"] = f"{p[0]}x{p[1]}"
            if info["cursor"] == "unknown":
                m = subprocess.run(["xdotool", "getmouselocation"], capture_output=True, text=True)
                if m.returncode == 0:
                    info["cursor"] = m.stdout.strip()
            w = subprocess.run(["xdotool", "getactivewindow", "getwindowname"], capture_output=True, text=True)
            if w.returncode == 0:
                info["active_window"] = w.stdout.strip()
        if shutil.which("wmctrl"):
            wl = subprocess.run(["wmctrl", "-lG"], capture_output=True, text=True)
            if wl.returncode == 0:
                info["windows"] = wl.stdout.strip()
        return info

    def _capture_mss_bgr(self):
        mss_mod = _get_mss()
        cv2, np = _get_cv2()
        if mss_mod is None or np is None:
            return None
        try:
            with mss_mod.mss() as sct:
                mon = sct.monitors[0]
                shot = sct.grab(mon)
                frame = np.array(shot)[:, :, :3].copy()
                return frame
        except Exception:
            return None

    def _capture_raw_screen(self, active_only: bool = False) -> Path | None:
        ts = time.strftime("%Y%m%d_%H%M%S")
        jpg_path = SCREENS_DIR / f"screen_{ts}.jpg"
        png_path = SCREENS_DIR / f"screen_{ts}.png"

        # Fast ~25ms capture via mss + OpenCV
        if not active_only:
            cv2, _np = _get_cv2()
            frame = self._capture_mss_bgr()
            if frame is not None and cv2 is not None:
                cv2.imwrite(str(jpg_path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                if jpg_path.exists():
                    return jpg_path

            pag = _get_pyautogui()
            if pag:
                try:
                    img = pag.screenshot()
                    img.convert("RGB").save(jpg_path, "JPEG", quality=85)
                    return jpg_path
                except Exception:
                    pass

        if sys.platform == "darwin" and shutil.which("screencapture"):
            res = subprocess.run(["screencapture", "-x", str(png_path)], capture_output=True, text=True)
            if res.returncode == 0 and png_path.exists():
                return png_path

        session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        if session_type == "wayland" and shutil.which("grim"):
            res = subprocess.run(["grim", str(png_path)], capture_output=True, text=True)
            if res.returncode == 0 and png_path.exists():
                return png_path

        if shutil.which("scrot"):
            cmd = ["scrot", "-o", "-q", "85"] + (["-u"] if active_only else []) + [str(jpg_path)]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and jpg_path.exists():
                return jpg_path

        if shutil.which("import"):
            target = "root"
            if active_only and shutil.which("xdotool"):
                wid = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True)
                if wid.returncode == 0 and wid.stdout.strip():
                    target = wid.stdout.strip()
            res = subprocess.run(["import", "-window", target, "-quality", "85", str(jpg_path)], capture_output=True, text=True)
            if res.returncode == 0 and jpg_path.exists():
                return jpg_path

        if shutil.which("gnome-screenshot"):
            cmd = ["gnome-screenshot", "-f", str(png_path)] + (["-w"] if active_only else [])
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and png_path.exists():
                return png_path
        return None

    def _tool_screen_info(self, _args: dict) -> tuple[bool, str, str]:
        m = self._desktop_metrics()
        pag = _get_pyautogui() is not None
        pm, _ = _get_pynput()
        cv2, _ = _get_cv2()
        mss_ok = _get_mss() is not None
        ocr_ok = False
        try:
            import importlib.util
            ocr_ok = importlib.util.find_spec("rapidocr_onnxruntime") is not None
        except Exception:
            pass
        moli = find_moli_bin()
        backends = [
            f"mss={'yes' if mss_ok else 'no'}",
            f"RapidOCR={'yes' if ocr_ok else 'no'}",
            f"PyAutoGUI={'yes' if pag else 'no'}",
            f"pynput={'yes' if pm else 'no'}",
            f"OpenCV={'yes' if cv2 else 'no'}",
            f"Moli={'yes' if moli else 'no'}",
        ]
        out = (
            f"Resolution: {m['resolution']}\n"
            f"Cursor: {m['cursor']}\n"
            f"Active Window: {m['active_window']}\n"
            f"Backends: {', '.join(backends)}\n"
        )
        if m["windows"]:
            out += f"\nOpen Windows (id desktop x y w h host title):\n{m['windows']}"
        return True, f"{m['resolution']} · {m['active_window'][:36]}", out

    def _tool_screen_capture(self, args: dict) -> tuple[bool, str, str]:
        active_only = bool(args.get("active_window_only", False))
        grid = bool(args.get("grid", False))
        region = args.get("region")

        raw_path = self._capture_raw_screen(active_only=active_only)
        if raw_path is None:
            return False, "No screenshot tool found", "Run 'nvchat --check' to install mss/screenshot tools."

        if self.last_screen_path and self.last_screen_path.exists():
            self.prev_screen_path = self.last_screen_path
        self.last_screen_path = raw_path

        send_path = raw_path
        cv2, _np = _get_cv2()
        offset_note = ""

        if cv2 is not None and (region or grid):
            img = cv2.imread(str(raw_path))
            if img is not None:
                ih, iw = img.shape[:2]
                ox, oy = 0, 0
                if isinstance(region, list) and len(region) == 4:
                    rx, ry, rw, rh = [int(v) for v in region]
                    x1, y1 = max(0, rx), max(0, ry)
                    x2, y2 = min(iw, x1 + max(10, rw)), min(ih, y1 + max(10, rh))
                    if x2 > x1 and y2 > y1:
                        img = img[y1:y2, x1:x2]
                        ox, oy = x1, y1
                        offset_note = f" (cropped origin x={ox}, y={oy})"
                if grid:
                    gh, gw = img.shape[:2]
                    step = 200 if gw >= 800 else 100
                    for gx in range(step, gw, step):
                        cv2.line(img, (gx, 0), (gx, gh), (0, 210, 90), 1)
                        cv2.putText(img, str(ox + gx), (gx + 3, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 120), 1)
                    for gy in range(step, gh, step):
                        cv2.line(img, (0, gy), (gw, gy), (0, 210, 90), 1)
                        cv2.putText(img, str(oy + gy), (6, gy - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 120), 1)
                send_path = raw_path.with_name(raw_path.stem + "_annot.jpg")
                cv2.imwrite(str(send_path), img, [int(cv2.IMWRITE_JPEG_QUALITY), 86])

        w, h = _image_dimensions(send_path)
        mime = "image/jpeg" if send_path.suffix == ".jpg" else "image/png"
        b64 = base64.b64encode(send_path.read_bytes()).decode("ascii")
        self.pending_image = {
            "url": f"data:{mime};base64,{b64}",
            "path": str(send_path),
            "width": w,
            "height": h,
        }
        metrics = self._desktop_metrics()
        dim_str = f"{w}x{h}" if w and h else metrics["resolution"]
        summary = f"Captured {dim_str}{offset_note} ({send_path.stat().st_size // 1024} KB)"
        detail = (
            f"Captured desktop screenshot to {send_path} ({dim_str}){offset_note}.\n"
            f"Full screen resolution: {metrics['resolution']}\n"
            f"Cursor: {metrics['cursor']}\n"
            f"Active window: {metrics['active_window']}"
        )
        return True, summary, detail

    def _tool_screen_ocr(self, args: dict) -> tuple[bool, str, str]:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception:
            return False, "RapidOCR not installed", "Run 'nvchat --check' to install rapidocr-onnxruntime."

        if self._ocr_engine is None:
            self._ocr_engine = RapidOCR()

        query = (args.get("query") or "").strip().lower()
        region = args.get("region")
        min_score = float(args.get("min_score", 0.5))

        cv2, _np = _get_cv2()
        img = self._capture_mss_bgr()
        if img is None:
            raw_path = self._capture_raw_screen(active_only=False)
            if raw_path is None:
                return False, "Screenshot failed", "Could not capture screen for OCR."
            if cv2 is not None:
                img = cv2.imread(str(raw_path))
            else:
                img = str(raw_path)

        ox, oy = 0, 0
        if isinstance(region, list) and len(region) == 4 and not isinstance(img, str):
            ih, iw = img.shape[:2]
            rx, ry, rw, rh = [int(v) for v in region]
            x1, y1 = max(0, rx), max(0, ry)
            x2, y2 = min(iw, x1 + max(10, rw)), min(ih, y1 + max(10, rh))
            if x2 > x1 and y2 > y1:
                img = img[y1:y2, x1:x2]
                ox, oy = x1, y1

        t0 = time.monotonic()
        result, _elapse = self._ocr_engine(img)
        dt = time.monotonic() - t0
        if not result:
            return True, f"0 text blocks ({dt:.2f}s)", "No text detected on screen."

        items = []
        for box, text, score in result:
            sc = float(score)
            if sc < min_score:
                continue
            cx = ox + int(sum(pt[0] for pt in box) / 4)
            cy = oy + int(sum(pt[1] for pt in box) / 4)
            if query and query not in text.lower():
                continue
            items.append((cy, cx, sc, text))

        items.sort()
        if not items:
            return True, f"0 matches for '{query}' ({dt:.2f}s)", f"OCR scanned screen in {dt:.2f}s; no text matched '{query}'."

        lines = [f"[x={cx}, y={cy}] ({sc:.2f}) {txt}" for cy, cx, sc, txt in items[:150]]
        if len(items) > 150:
            lines.append(f"...(+{len(items) - 150} more lines)")
        return True, f"{len(items)} text blocks ({dt:.2f}s)", "\n".join(lines)

    def _tool_screen_analyze(self, args: dict) -> tuple[bool, str, str]:
        cv2, np = _get_cv2()
        if cv2 is None:
            return False, "OpenCV not installed", "Run 'nvchat --check' to install opencv-python-headless."

        action = args["action"]
        cur_img = self._capture_mss_bgr()
        cur_path = None
        if cur_img is None:
            cur_path = self._capture_raw_screen(active_only=False)
            if cur_path is None:
                return False, "Screenshot failed", "Could not capture screen."
            cur_img = cv2.imread(str(cur_path))
        if cur_img is None:
            return False, "Read failed", "OpenCV could not read screenshot."

        if action == "find_template":
            tp = self._resolve(args.get("template_path", ""))
            if not tp.is_file():
                return False, f"Template missing: {tp}", f"Template file not found: {tp}"
            tmpl = cv2.imread(str(tp))
            if tmpl is None:
                return False, "Invalid template", "OpenCV could not decode template image."
            res = cv2.matchTemplate(cur_img, tmpl, cv2.TM_CCOEFF_NORMED)
            _min_v, max_v, _min_loc, max_loc = cv2.minMaxLoc(res)
            th, tw = tmpl.shape[:2]
            cx, cy = max_loc[0] + tw // 2, max_loc[1] + th // 2
            thresh = float(args.get("threshold", 0.8))
            return (
                max_v >= thresh,
                f"match={max_v:.3f} @ ({cx},{cy})",
                f"Template match confidence={max_v:.3f} (threshold={thresh}). Box=({max_loc[0]}, {max_loc[1]}, {tw}, {th}), center=({cx}, {cy}).",
            )

        if cur_path is None:
            cur_path = SCREENS_DIR / "last_analyze.jpg"
            cv2.imwrite(str(cur_path), cur_img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])

        if action == "diff":
            if not self.last_screen_path or not self.last_screen_path.exists():
                self.last_screen_path = cur_path
                return True, "Baseline saved", "Saved initial screen baseline. Call diff again after an action."
            prev_img = cv2.imread(str(self.last_screen_path))
            self.prev_screen_path = self.last_screen_path
            self.last_screen_path = cur_path
            if prev_img is None or prev_img.shape != cur_img.shape:
                return False, "Resolution mismatch", "Previous screenshot cannot be diffed."
            diff = cv2.absdiff(prev_img, cur_img)
            gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
            _, thresh_img = cv2.threshold(gray, 25, 255, cv2.THRESH_BINARY)
            contours, _ = cv2.findContours(thresh_img, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            boxes = []
            for c in contours:
                x, y, w, h = cv2.boundingRect(c)
                if w * h >= 150:
                    boxes.append((w * h, x, y, w, h, x + w // 2, y + h // 2))
            boxes.sort(reverse=True)
            if not boxes:
                return True, "No visual changes", "No significant screen changes detected."
            lines = [f"- changed region x={x} y={y} w={w} h={h} center=({cx},{cy})" for _, x, y, w, h, cx, cy in boxes[:15]]
            return True, f"{len(boxes)} changed regions", "\n".join(lines)

        if action == "detect_ui":
            self.last_screen_path = cur_path
            gray = cv2.cvtColor(cur_img, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 50, 150)
            kernel = np.ones((3, 3), np.uint8)
            dilated = cv2.dilate(edges, kernel, iterations=1)
            contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            candidates = []
            for c in contours:
                x, y, w, h = cv2.boundingRect(c)
                if 20 <= w <= 900 and 16 <= h <= 300:
                    candidates.append((y, x, w, h, x + w // 2, y + h // 2))
            candidates.sort()
            lines = [f"- box x={x} y={y} w={w} h={h} -> center=({cx}, {cy})" for y, x, w, h, cx, cy in candidates[:40]]
            return True, f"Detected {len(candidates)} UI boxes", "\n".join(lines) or "No UI boxes detected."

        return False, f"Unknown action: {action}", "Invalid screen_analyze action."

    def _tool_clipboard(self, args: dict) -> tuple[bool, str, str]:
        pyperclip = _get_pyperclip()
        if pyperclip is None:
            return False, "pyperclip not installed", "Run 'nvchat --check' to install pyperclip + xclip."

        action = args["action"]
        if action == "read":
            txt = pyperclip.paste() or ""
            return True, f"Read {len(txt)} chars", txt[:12000] or "(clipboard empty)"

        text = args.get("text", "")
        if action == "write":
            pyperclip.copy(text)
            return True, f"Copied {len(text)} chars", f"Copied {len(text)} characters to clipboard."

        if action == "paste":
            pyperclip.copy(text)
            time.sleep(0.05)
            term_paste = bool(args.get("terminal_paste", False))
            _, pynput_kb = _get_pynput()
            pag = _get_pyautogui()
            if pynput_kb is not None:
                ctrl = pynput_kb.Controller()
                mod_key = pynput_kb.Key.cmd if sys.platform == "darwin" else pynput_kb.Key.ctrl
                ctrl.press(mod_key)
                if term_paste:
                    ctrl.press(pynput_kb.Key.shift)
                ctrl.press("v")
                ctrl.release("v")
                if term_paste:
                    ctrl.release(pynput_kb.Key.shift)
                ctrl.release(mod_key)
                return True, f"Pasted {len(text)} chars", f"Copied and pasted {len(text)} characters."
            if pag is not None:
                if term_paste:
                    pag.hotkey("ctrl", "shift", "v")
                else:
                    pag.hotkey("command" if sys.platform == "darwin" else "ctrl", "v")
                return True, f"Pasted {len(text)} chars", f"Copied and pasted {len(text)} characters."
            return False, "No paste hotkey backend", "Copied to clipboard, but neither pynput nor PyAutoGUI could send paste hotkey."

        return False, f"Unknown clipboard action: {action}", "Invalid clipboard action."

    def _tool_system_info(self, args: dict) -> tuple[bool, str, str]:
        psutil = _get_psutil()
        if psutil is None:
            return False, "psutil not installed", "Run 'nvchat --check' to install psutil."

        cpu_pct = psutil.cpu_percent(interval=0.2)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(str(self.cwd))
        lines = [
            f"CPU: {cpu_pct:.1f}% ({psutil.cpu_count(logical=True)} cores)",
            f"RAM: {mem.used / (1024**3):.1f} / {mem.total / (1024**3):.1f} GB ({mem.percent:.0f}%)",
            f"Disk ({self.cwd}): {disk.used / (1024**3):.1f} / {disk.total / (1024**3):.1f} GB ({disk.percent:.0f}%)",
        ]

        bat = psutil.sensors_battery()
        if bat is not None:
            plug = "AC plugged" if bat.power_plugged else "on battery"
            mins = f", {bat.secsleft // 60}m left" if (not bat.power_plugged and bat.secsleft > 0) else ""
            lines.append(f"Battery: {bat.percent:.0f}% ({plug}{mins})")

        if hasattr(psutil, "sensors_temperatures"):
            temps = psutil.sensors_temperatures() or {}
            t_parts = []
            for chip, entries in temps.items():
                if entries:
                    t_parts.append(f"{chip}:{entries[0].current:.0f}C")
            if t_parts:
                lines.append("Temps: " + ", ".join(t_parts[:4]))

        top_n = max(1, min(int(args.get("top_processes", 8)), 20))
        procs = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                info = p.info
                procs.append((info.get("memory_percent") or 0.0, info.get("cpu_percent") or 0.0, info.get("pid"), info.get("name")))
            except Exception:
                continue
        procs.sort(reverse=True)
        lines.append("\nTop processes (RAM% / CPU%):")
        for mp, cp, pid, pname in procs[:top_n]:
            lines.append(f"  pid {pid:<6} {str(pname)[:24]:<24} RAM:{mp:4.1f}% CPU:{cp:4.1f}%")

        bat_str = f" · Bat {bat.percent:.0f}%" if bat is not None else ""
        summary = f"CPU {cpu_pct:.0f}% · RAM {mem.percent:.0f}%{bat_str}"
        return True, summary, "\n".join(lines)

    def _tool_mouse_control(self, args: dict) -> tuple[bool, str, str]:
        action = args["action"]
        x = args.get("x")
        y = args.get("y")
        duration = max(0.0, min(float(args.get("duration", 0.2)), 2.0))

        pag = _get_pyautogui()
        pynput_mouse, _ = _get_pynput()

        if pag is not None:
            if action == "move":
                if x is None or y is None:
                    return False, "Missing x,y", "move requires x and y."
                pag.moveTo(int(x), int(y), duration=duration)
            elif action == "move_rel":
                pag.moveRel(int(args.get("dx", 0)), int(args.get("dy", 0)), duration=duration)
            elif action in ("click", "double_click", "right_click", "middle_click"):
                if x is not None and y is not None:
                    pag.moveTo(int(x), int(y), duration=duration)
                if action == "click":
                    pag.click()
                elif action == "double_click":
                    pag.doubleClick(interval=0.08)
                elif action == "right_click":
                    pag.rightClick()
                elif action == "middle_click":
                    pag.middleClick()
            elif action in ("mouse_down", "mouse_up"):
                if x is not None and y is not None:
                    pag.moveTo(int(x), int(y), duration=duration)
                if pynput_mouse:
                    ctrl = pynput_mouse.Controller()
                    ctrl.press(pynput_mouse.Button.left) if action == "mouse_down" else ctrl.release(pynput_mouse.Button.left)
                else:
                    pag.mouseDown() if action == "mouse_down" else pag.mouseUp()
            elif action == "drag":
                to_x, to_y = args.get("to_x"), args.get("to_y")
                if x is None or y is None or to_x is None or to_y is None:
                    return False, "Missing drag coords", "drag requires x, y, to_x, to_y."
                pag.moveTo(int(x), int(y), duration=min(0.15, duration))
                pag.dragTo(int(to_x), int(to_y), duration=max(0.25, duration), button="left")
            elif action == "scroll":
                if x is not None and y is not None:
                    pag.moveTo(int(x), int(y), duration=duration)
                direction = (args.get("direction") or "down").lower()
                amount = max(1, min(int(args.get("amount", 4)), 40))
                if pynput_mouse:
                    ctrl = pynput_mouse.Controller()
                    if direction == "up":
                        ctrl.scroll(0, amount)
                    elif direction == "down":
                        ctrl.scroll(0, -amount)
                    elif direction == "left":
                        ctrl.scroll(-amount, 0)
                    elif direction == "right":
                        ctrl.scroll(amount, 0)
                else:
                    pag.scroll(amount if direction == "up" else -amount)
            else:
                return False, f"Unknown mouse action: {action}", "Invalid mouse action."

            time.sleep(0.15)
            pos = pag.position()
            return True, f"{action} @ ({pos.x},{pos.y}) [PyAutoGUI]", f"Executed {action} via PyAutoGUI/pynput. Cursor now at ({pos.x}, {pos.y})."

        if not shutil.which("xdotool"):
            return False, "Missing PyAutoGUI & xdotool", "Run 'nvchat --check' to install PyAutoGUI + pynput."

        cmd = ["xdotool"]
        if x is not None and y is not None:
            cmd += ["mousemove", "--sync", str(int(x)), str(int(y))]
        if action == "move":
            if x is None or y is None:
                return False, "Missing x,y", "move requires x and y."
        elif action == "move_rel":
            cmd = ["xdotool", "mousemove_relative", "--", str(int(args.get("dx", 0))), str(int(args.get("dy", 0)))]
        elif action == "click":
            cmd += ["click", "1"]
        elif action == "double_click":
            cmd += ["click", "--repeat", "2", "--delay", "80", "1"]
        elif action == "right_click":
            cmd += ["click", "3"]
        elif action == "middle_click":
            cmd += ["click", "2"]
        elif action == "mouse_down":
            cmd += ["mousedown", "1"]
        elif action == "mouse_up":
            cmd += ["mouseup", "1"]
        elif action == "drag":
            to_x, to_y = args.get("to_x"), args.get("to_y")
            cmd = ["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "mousedown", "1", "sleep", "0.1", "mousemove", "--sync", str(int(to_x)), str(int(to_y)), "mouseup", "1"]
        elif action == "scroll":
            direction = (args.get("direction") or "down").lower()
            amount = max(1, min(int(args.get("amount", 4)), 30))
            btn = {"up": "4", "down": "5", "left": "6", "right": "7"}.get(direction, "5")
            cmd += ["click", "--repeat", str(amount), "--delay", "30", btn]
        else:
            return False, f"Unknown mouse action: {action}", "Invalid mouse action."

        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            return False, "xdotool failed", res.stderr.strip()
        time.sleep(0.15)
        loc = subprocess.run(["xdotool", "getmouselocation"], capture_output=True, text=True).stdout.strip()
        return True, f"{action} (xdotool fallback)", f"Executed {action}. {loc}"

    def _tool_keyboard_control(self, args: dict) -> tuple[bool, str, str]:
        action = args["action"]
        _, pynput_kb = _get_pynput()
        pag = _get_pyautogui()

        if action == "type":
            text = args.get("text", "")
            delay_s = max(0.001, min(int(args.get("delay_ms", 12)), 200) / 1000.0)
            if pynput_kb is not None:
                ctrl = pynput_kb.Controller()
                for ch in text:
                    if ch == "\n":
                        ctrl.press(pynput_kb.Key.enter)
                        ctrl.release(pynput_kb.Key.enter)
                    elif ch == "\t":
                        ctrl.press(pynput_kb.Key.tab)
                        ctrl.release(pynput_kb.Key.tab)
                    else:
                        ctrl.type(ch)
                    time.sleep(delay_s)
                return True, f"Typed {len(text)} chars (pynput)", f"Typed {len(text)} characters via pynput."
            if pag is not None:
                pag.write(text, interval=delay_s)
                return True, f"Typed {len(text)} chars (PyAutoGUI)", f"Typed {len(text)} characters via PyAutoGUI."
            if shutil.which("xdotool"):
                res = subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", str(int(delay_s * 1000)), "--", text], capture_output=True, text=True, timeout=30)
                if res.returncode != 0:
                    return False, "Typing failed", res.stderr.strip()
                return True, f"Typed {len(text)} chars (xdotool)", f"Typed {len(text)} characters."
            return False, "No keyboard backend", "Run 'nvchat --check' to install pynput + PyAutoGUI."

        raw_keys = args.get("keys", "").strip()
        if not raw_keys:
            return False, "Missing keys", "Provide 'keys' string."

        if action in ("key_down", "key_up", "hold") and pynput_kb is not None:
            ctrl = pynput_kb.Controller()
            k_obj = _map_pynput_key(raw_keys, pynput_kb)
            if action == "key_down":
                ctrl.press(k_obj)
                return True, f"Held down {raw_keys}", f"Pressed and held {raw_keys}."
            if action == "key_up":
                ctrl.release(k_obj)
                return True, f"Released {raw_keys}", f"Released {raw_keys}."
            dur = max(0.05, min(float(args.get("duration", 0.5)), 5.0))
            ctrl.press(k_obj)
            time.sleep(dur)
            ctrl.release(k_obj)
            return True, f"Held {raw_keys} ({dur:.2f}s)", f"Held {raw_keys} for {dur:.2f}s."

        if action == "key":
            parts = [p.strip() for p in raw_keys.split("+") if p.strip()]
            if pynput_kb is not None and len(parts) > 1:
                ctrl = pynput_kb.Controller()
                mapped = [_map_pynput_key(p, pynput_kb) for p in parts]
                for mk in mapped[:-1]:
                    ctrl.press(mk)
                ctrl.press(mapped[-1])
                ctrl.release(mapped[-1])
                for mk in reversed(mapped[:-1]):
                    ctrl.release(mk)
                time.sleep(0.15)
                return True, f"Hotkey {raw_keys} (pynput)", f"Pressed hotkey {raw_keys}."
            if pag is not None:
                pag_keys = [p.lower().replace("return", "enter").replace("super_l", "win").replace("super", "win") for p in parts]
                pag.hotkey(*pag_keys)
                time.sleep(0.15)
                return True, f"Pressed {raw_keys} (PyAutoGUI)", f"Pressed {raw_keys}."
            if shutil.which("xdotool"):
                norm = _normalize_hotkey_xdotool(raw_keys)
                res = subprocess.run(["xdotool", "key", "--clearmodifiers", norm], capture_output=True, text=True, timeout=10)
                if res.returncode != 0:
                    return False, f"Key '{norm}' failed", res.stderr.strip()
                return True, f"Pressed {norm} (xdotool)", f"Pressed {norm}."

        return False, f"Unsupported keyboard action: {action}", "Install pynput + PyAutoGUI via 'nvchat --check'."

    def _run_moli_fetch(self, moli_bin: str, url: str, fmt: str, wait_selector: str = "") -> tuple[bool, bytes, str]:
        dump_arg = "semantic_tree_text" if fmt == "semantic_tree" else fmt
        base_flags = ["--dump", dump_arg]
        if fmt == "screenshot":
            base_flags = ["--layout", "--dump", "screenshot"]

        candidates = []
        if wait_selector:
            candidates.append([moli_bin, "fetch", *base_flags, "--wait-selector", wait_selector, url])
        else:
            candidates.append([moli_bin, "fetch", *base_flags, "--wait", "done", url])
            candidates.append([moli_bin, "fetch", *base_flags, "--wait-until", "done", url])
        candidates.append([moli_bin, "fetch", *base_flags, url])

        last_err = ""
        for cmd in candidates:
            res = subprocess.run(cmd, capture_output=True, timeout=35)
            if res.returncode == 0 and res.stdout:
                return True, res.stdout, ""
            last_err = res.stderr.decode("utf-8", errors="replace").strip()
            if "unexpected argument" not in last_err.lower() and "unknown" not in last_err.lower():
                break
        return False, b"", last_err or "moli fetch failed"

    def _tool_web_fetch(self, args: dict) -> tuple[bool, str, str]:
        url = args["url"].strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        fmt = (args.get("format") or "markdown").lower()
        wait_selector = (args.get("wait_selector") or "").strip()

        moli_bin = find_moli_bin()
        if moli_bin:
            ok, raw_bytes, _err = self._run_moli_fetch(moli_bin, url, fmt, wait_selector)
            if ok:
                if fmt == "screenshot":
                    ts = time.strftime("%Y%m%d_%H%M%S")
                    shot_path = SCREENS_DIR / f"moli_web_{ts}.png"
                    shot_path.write_bytes(raw_bytes)
                    w, h = _image_dimensions(shot_path)
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    self.pending_image = {
                        "url": f"data:image/png;base64,{b64}",
                        "path": str(shot_path),
                        "width": w,
                        "height": h,
                    }
                    return True, f"Moli screenshot {w}x{h} ({len(raw_bytes) // 1024} KB)", f"Rendered headless webpage screenshot of {url} via Moli ({w}x{h}) saved to {shot_path}."
                text = raw_bytes.decode("utf-8", errors="replace")
                return True, f"Moli ({fmt}): {len(text)} chars", text[:16000]

        if fmt == "screenshot":
            return False, "Moli screenshot failed", "Moli could not render screenshot. Run 'nvchat --check' to verify Moli."

        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read(500_000).decode("utf-8", errors="replace")
            if "json" in ctype or "text/plain" in ctype or fmt == "html":
                return True, f"Fetched {len(raw)} chars (urllib)", raw[:14000]
        ext = _TextExtractor()
        ext.feed(raw)
        text = ext.get_text()
        out = text[:12000]
        if ext.links[:15]:
            out += "\n\n[Top Links]\n" + "\n".join(f"- {lbl}: {href}" for lbl, href in ext.links[:15])
        return True, f"Fetched {len(text)} chars (urllib)", out or "(empty page)"

    def _tool_web_search(self, args: dict) -> tuple[bool, str, str]:
        query = args["query"].strip()
        limit = min(int(args.get("limit", 6)), 12)
        search_url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query)

        html = ""
        try:
            req = urllib.request.Request(search_url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="replace")
        except Exception:
            html = ""

        parser = _DuckDuckGoParser()
        if html:
            parser.feed(html)

        results = parser.results[:limit]
        if results:
            lines = []
            for i, r in enumerate(results, 1):
                href = r["url"]
                if "uddg=" in href:
                    href = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg", [href])[0]
                lines.append(f"{i}. {r['title'].strip()}\n   URL: {href}\n   {r['snippet'].strip()}")
            return True, f"Found {len(results)} results", "\n\n".join(lines)

        moli_bin = find_moli_bin()
        if moli_bin:
            ok, raw_bytes, _err = self._run_moli_fetch(moli_bin, search_url, "markdown")
            if ok:
                md = raw_bytes.decode("utf-8", errors="replace")
                return True, "Searched via Moli", md[:12000]

        return True, "0 results", "No search results parsed."

    def _tool_moli_server(self, args: dict) -> tuple[bool, str, str]:
        action = args["action"]
        moli_bin = find_moli_bin()
        if not moli_bin:
            return False, "Moli not installed", "Run 'nvchat --check' to install Moli."

        if action == "status":
            if self._moli_proc and self._moli_proc.poll() is None:
                return True, f"Running (port {self._moli_port}, pid {self._moli_proc.pid})", f"Moli automation server active on port {self._moli_port} (CDP/WebDriver)."
            return True, "Stopped", "Moli automation server is not running."

        if action == "stop":
            if self._moli_proc and self._moli_proc.poll() is None:
                self._moli_proc.terminate()
                self._moli_proc.wait(timeout=5)
                self._moli_proc = None
                return True, "Stopped Moli server", "Terminated Moli server."
            return True, "Already stopped", "Moli server was not running."

        if action == "start":
            if self._moli_proc and self._moli_proc.poll() is None:
                return True, f"Already running (port {self._moli_port})", f"Moli server already active on port {self._moli_port}."
            port = int(args.get("port", 9222))
            layout = bool(args.get("layout", True))
            cmd = [moli_bin, "serve", "--port", str(port)]
            if layout:
                cmd.append("--layout")
            log_path = SESSION_DIR / "moli_serve.log"
            fh = open(log_path, "w", encoding="utf-8")
            self._moli_proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
            self._moli_port = port
            time.sleep(0.5)
            if self._moli_proc.poll() is not None:
                err_txt = log_path.read_text(encoding="utf-8", errors="replace")[-1000:]
                return False, "Moli server exited", err_txt or "Failed to start moli serve."
            return True, f"Moli serve on :{port} (pid {self._moli_proc.pid})", f"Moli CDP/WebDriver server listening on http://127.0.0.1:{port}."

        return False, f"Unknown action: {action}", "Invalid moli_server action."

    def _tool_browser_open(self, args: dict) -> tuple[bool, str, str]:
        url = args["url"].strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        openers = ("open",) if sys.platform == "darwin" else ("xdg-open", "firefox", "google-chrome", "chromium", "brave-browser")
        for browser in openers:
            if shutil.which(browser):
                proc = subprocess.Popen([browser, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True, f"Opened in {browser} (pid {proc.pid})", f"Opened {url} via {browser}."
        return False, "No browser opener found", "Could not find a desktop browser opener."

    def _tool_bash(self, args: dict) -> tuple[bool, str, str]:
        cmd = args["command"]
        timeout = min(int(args.get("timeout", 60)), 300)
        t0 = time.monotonic()
        res = subprocess.run(["bash", "-lc", cmd], cwd=str(self.cwd), capture_output=True, text=True, timeout=timeout)
        dt = time.monotonic() - t0
        out = res.stdout or ""
        if res.stderr:
            out += ("\n[stderr]\n" if out else "[stderr]\n") + res.stderr
        out = out.strip() or "(no output)"
        if len(out) > 16000:
            out = out[:16000] + "\n...[truncated]..."
        return res.returncode == 0, f"exit {res.returncode} · {len(out.splitlines())} lines ({dt:.2f}s)", out

    def _tool_open_terminal(self, args: dict) -> tuple[bool, str, str]:
        cmd = (args.get("command") or "").strip()
        target_cwd = str(self._resolve(args.get("cwd", ".")))
        keep_open = args.get("keep_open", True)
        title = args.get("title") or "nvchat terminal"
        shell_cmd = (f"{cmd}; exec bash" if keep_open else cmd) if cmd else ""

        if sys.platform == "darwin" and shutil.which("osascript"):
            script_cmd = f"cd {shlex.quote(target_cwd)}" + (f" && {cmd}" if cmd else "")
            osa = f'tell application "Terminal" to do script "{script_cmd.replace(chr(34), chr(92) + chr(34))}"'
            proc = subprocess.Popen(["osascript", "-e", osa], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True, f"Launched Terminal.app (pid {proc.pid})", f"Opened macOS Terminal in {target_cwd}."

        candidates = [
            ("gnome-terminal", lambda: ["gnome-terminal", f"--working-directory={target_cwd}", "--title", title] + (["--", "bash", "-lc", shell_cmd] if shell_cmd else [])),
            ("mate-terminal", lambda: ["mate-terminal", f"--working-directory={target_cwd}", "--title", title] + (["--", "bash", "-lc", shell_cmd] if shell_cmd else [])),
            ("xfce4-terminal", lambda: ["xfce4-terminal", f"--working-directory={target_cwd}", "--title", title] + (["-e", f"bash -lc {shlex.quote(shell_cmd)}"] if shell_cmd else [])),
            ("tilix", lambda: ["tilix", f"--working-directory={target_cwd}"] + (["-e", f"bash -lc {shlex.quote(shell_cmd)}"] if shell_cmd else [])),
            ("kitty", lambda: ["kitty", "--directory", target_cwd, "--title", title] + (["bash", "-lc", shell_cmd] if shell_cmd else [])),
            ("alacritty", lambda: ["alacritty", "--working-directory", target_cwd, "--title", title] + (["-e", "bash", "-lc", shell_cmd] if shell_cmd else [])),
            ("konsole", lambda: ["konsole", "--workdir", target_cwd] + (["-e", "bash", "-lc", shell_cmd] if shell_cmd else [])),
            ("x-terminal-emulator", lambda: ["x-terminal-emulator"] + (["-e", f"bash -lc {shlex.quote(shell_cmd)}"] if shell_cmd else [])),
        ]
        for bin_name, build_cmd in candidates:
            if shutil.which(bin_name):
                proc = subprocess.Popen(build_cmd(), cwd=target_cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True, f"Launched {bin_name} (pid {proc.pid})", f"Opened new {bin_name} window (pid {proc.pid}) in {target_cwd}."
        return False, "No terminal emulator found", "No supported desktop terminal emulator found."

    def _tool_terminal_session(self, args: dict) -> tuple[bool, str, str]:
        action = args["action"]
        sid = re.sub(r"[^a-zA-Z0-9_-]", "", args.get("session_id") or "default")
        tmux_name = f"nvchat_{sid}"
        if shutil.which("tmux"):
            if action == "start":
                cmd = args.get("command") or "bash"
                subprocess.run(["tmux", "kill-session", "-t", tmux_name], capture_output=True)
                res = subprocess.run(["tmux", "new-session", "-d", "-s", tmux_name, "-c", str(self.cwd), "bash", "-lc", f"{cmd}; exec bash"], capture_output=True, text=True)
                if res.returncode != 0:
                    return False, "tmux start failed", res.stderr.strip()
                time.sleep(0.3)
                cap = subprocess.run(["tmux", "capture-pane", "-t", tmux_name, "-p"], capture_output=True, text=True)
                return True, f"Started tmux '{sid}'", cap.stdout.strip() or f"Session '{sid}' started."
            if action == "send":
                res = subprocess.run(["tmux", "send-keys", "-t", tmux_name, args.get("command", ""), "C-m"], capture_output=True, text=True)
                if res.returncode != 0:
                    return False, f"Session '{sid}' not found", res.stderr.strip()
                time.sleep(0.4)
                cap = subprocess.run(["tmux", "capture-pane", "-t", tmux_name, "-p"], capture_output=True, text=True)
                return True, f"Sent to '{sid}'", cap.stdout.strip() or "(sent)"
            if action == "read":
                n = int(args.get("lines", 80))
                res = subprocess.run(["tmux", "capture-pane", "-t", tmux_name, "-p", "-S", f"-{n}"], capture_output=True, text=True)
                return (res.returncode == 0), f"Read '{sid}'", res.stdout.strip() or res.stderr.strip() or "(empty)"
            if action == "list":
                res = subprocess.run(["tmux", "list-sessions"], capture_output=True, text=True)
                out = "\n".join(ln for ln in res.stdout.splitlines() if "nvchat_" in ln) or "(no active nvchat tmux sessions)"
                return True, "Listed sessions", out
            if action == "kill":
                res = subprocess.run(["tmux", "kill-session", "-t", tmux_name], capture_output=True, text=True)
                return res.returncode == 0, f"Killed '{sid}'", res.stderr.strip() or f"Killed '{sid}'."

        log_path = SESSION_DIR / f"{sid}.log"
        if action == "start":
            cmd = args.get("command") or "sleep 3600"
            fh = open(log_path, "w", encoding="utf-8")
            proc = subprocess.Popen(["bash", "-lc", cmd], cwd=str(self.cwd), stdin=subprocess.PIPE, stdout=fh, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            self._bg_procs[sid] = {"proc": proc, "log": log_path, "fh": fh}
            time.sleep(0.3)
            return True, f"Started bg '{sid}' (pid {proc.pid})", log_path.read_text(encoding="utf-8", errors="replace")[-4000:] or f"Started pid {proc.pid}"
        if action == "send":
            entry = self._bg_procs.get(sid)
            if not entry or entry["proc"].poll() is not None:
                return False, f"'{sid}' not running", "Session not active."
            entry["proc"].stdin.write(args.get("command", "") + "\n")
            entry["proc"].stdin.flush()
            time.sleep(0.3)
            return True, f"Sent to '{sid}'", entry["log"].read_text(encoding="utf-8", errors="replace")[-4000:] or "(sent)"
        if action == "read":
            if not log_path.exists():
                return False, f"No log for '{sid}'", "Not found."
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return True, f"Read '{sid}'", "\n".join(lines[-int(args.get("lines", 80)):]) or "(empty)"
        if action == "list":
            rows = [f"{k}: pid={v['proc'].pid} [{'running' if v['proc'].poll() is None else 'exited'}]" for k, v in self._bg_procs.items()]
            return True, "Listed bg sessions", "\n".join(rows) or "(none)"
        if action == "kill":
            entry = self._bg_procs.pop(sid, None)
            if not entry:
                return False, "Not found", "Session not found."
            entry["proc"].terminate()
            entry["fh"].close()
            return True, f"Killed '{sid}'", f"Terminated '{sid}'."
        return False, "Unknown action", "Invalid action."

    def _tool_read_file(self, args: dict) -> tuple[bool, str, str]:
        p = self._resolve(args["path"])
        if not p.is_file():
            return False, f"Not found: {p}", f"File does not exist: {p}"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = min(len(lines), int(args.get("end_line", start + 249)))
        numbered = [f"{i:4d} │ {lines[i - 1]}" for i in range(start, end + 1)]
        return True, f"Read lines {start}-{end} of {len(lines)}", "\n".join(numbered) or "(empty file)"

    def _tool_write_file(self, args: dict) -> tuple[bool, str, str]:
        p = self._resolve(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        content = args["content"]
        p.write_text(content, encoding="utf-8")
        return True, f"Wrote {p.name} ({len(content.splitlines())} lines)", f"Wrote {p}."

    def _tool_edit_file(self, args: dict) -> tuple[bool, str, str]:
        p = self._resolve(args["path"])
        if not p.is_file():
            return False, f"Not found: {p}", f"File does not exist: {p}"
        raw = p.read_text(encoding="utf-8", errors="replace")
        old_t, new_t = args["old_text"], args["new_text"]
        cnt = raw.count(old_t)
        if cnt == 0:
            return False, "old_text not found", f"old_text not found in {p}."
        if cnt > 1:
            return False, f"Ambiguous ({cnt} matches)", f"old_text matched {cnt} times."
        p.write_text(raw.replace(old_t, new_t, 1), encoding="utf-8")
        return True, f"Edited {p.name}", f"Updated {p}."

    def _tool_list_files(self, args: dict) -> tuple[bool, str, str]:
        root = self._resolve(args.get("path", "."))
        max_depth = int(args.get("max_depth", 3))
        if not root.exists():
            return False, f"Not found: {root}", f"Path does not exist: {root}"
        items: list[str] = []
        base_parts = len(root.parts)
        for cur, dirs, files in os.walk(root):
            cur_p = Path(cur)
            dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS)
            if len(cur_p.parts) - base_parts >= max_depth:
                dirs[:] = []
            rel_dir = cur_p.relative_to(root)
            prefix = "" if str(rel_dir) == "." else f"{rel_dir}/"
            for d in dirs:
                items.append(f"{prefix}{d}/")
            for f in sorted(files):
                items.append(f"{prefix}{f}")
            if len(items) >= 250:
                items.append("...(truncated)")
                break
        return True, f"{len(items)} entries", "\n".join(items) or "(empty)"

    def _tool_grep_search(self, args: dict) -> tuple[bool, str, str]:
        pattern = args["pattern"]
        root = self._resolve(args.get("path", "."))
        if shutil.which("rg"):
            res = subprocess.run(["rg", "-n", "--max-count", "80", pattern, str(root)], capture_output=True, text=True, timeout=15)
            out = res.stdout.strip() or "(no matches)"
            return True, f"{len(out.splitlines())} matches" if out != "(no matches)" else "0 matches", out[:12000]
        rx = re.compile(pattern)
        hits: list[str] = []
        scan = [root] if root.is_file() else []
        if root.is_dir():
            for cur, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                scan.extend(Path(cur) / f for f in files)
        for fp in scan:
            try:
                text = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, ln in enumerate(text.splitlines(), 1):
                if rx.search(ln):
                    hits.append(f"{fp}:{idx}: {ln[:140]}")
                    if len(hits) >= 80:
                        break
            if len(hits) >= 80:
                break
        return True, f"{len(hits)} matches", "\n".join(hits) or "(no matches)"
        
