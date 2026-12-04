cat << 'EOF' > ~/nvchat/nvchat_cli/ui.py
import difflib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

IS_TTY = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

RESET = "\033[0m" if IS_TTY else ""
BOLD = "\033[1m" if IS_TTY else ""
DIM = "\033[2m" if IS_TTY else ""

ORANGE = "\033[38;5;209m" if IS_TTY else ""
CYAN = "\033[38;5;81m" if IS_TTY else ""
GREEN = "\033[38;5;114m" if IS_TTY else ""
YELLOW = "\033[38;5;221m" if IS_TTY else ""
RED = "\033[38;5;203m" if IS_TTY else ""
GRAY = "\033[38;5;244m" if IS_TTY else ""
WHITE = "\033[38;5;255m" if IS_TTY else ""
BG_CODE = "\033[48;5;235m" if IS_TTY else ""

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def rl_wrap(code: str) -> str:
    return f"\001{code}\002" if code else ""


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def visible_len(text: str) -> int:
    return len(strip_ansi(text))


def term_width(default: int = 88) -> int:
    cols = shutil.get_terminal_size((default, 24)).columns
    return max(56, min(cols, 110))


def short_model(model_id: str) -> str:
    return model_id.split("/")[-1] if "/" in model_id else model_id


def get_git_branch(cwd: Path) -> str:
    try:
        res = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(cwd), capture_output=True, text=True, timeout=1)
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def short_cwd(cwd: Path) -> str:
    home = str(Path.home())
    s = str(cwd)
    return "~" + s[len(home):] if s.startswith(home) else s


def draw_box(lines: list[str], border_color: str = ORANGE, title: str = "") -> None:
    w = term_width()
    inner = w - 4
    if title:
        t_vis = visible_len(title)
        print(f"{border_color}╭─ {title} " + "─" * max(1, w - 5 - t_vis) + f"╮{RESET}")
    else:
        print(f"{border_color}╭" + "─" * (w - 2) + f"╮{RESET}")
    for line in lines:
        vlen = visible_len(line)
        if vlen > inner:
            plain = strip_ansi(line)
            line = plain[: inner - 1] + "…"
            vlen = len(line)
        pad = " " * max(0, inner - vlen)
        print(f"{border_color}│{RESET} {line}{pad} {border_color}│{RESET}")
    print(f"{border_color}╰" + "─" * (w - 2) + f"╯{RESET}")


def print_banner(router_mode: str, tiers: dict[str, str], active_model: str, cwd: Path, yolo: bool, session_id: str) -> None:
    branch = get_git_branch(cwd)
    branch_txt = f" {GRAY}({CYAN}{branch}{GRAY}){RESET}" if branch else ""
    perm_txt = f"{RED}YOLO (auto-approve){RESET}" if yolo else f"{GREEN}Interactive Guard{RESET}"

    if router_mode == "auto":
        route_txt = (
            f"{YELLOW}⚡ AUTO{RESET}  "
            f"{GRAY}fast:{RESET}{CYAN}{short_model(tiers['fast'])}{RESET} "
            f"{GRAY}│ smart/vl:{RESET}{GREEN}{short_model(tiers['smart'])}{RESET}"
        )
    elif router_mode in ("fast", "smart", "heavy", "vision"):
        route_txt = f"{CYAN}{router_mode.upper()}{RESET} → {GREEN}{short_model(tiers[router_mode])}{RESET}"
    else:
        route_txt = f"{CYAN}MANUAL{RESET} → {GREEN}{short_model(active_model)}{RESET}"

    lines = [
        f"{ORANGE}{BOLD}✻ nvchat{RESET}  {WHITE}Desktop & Coding Agent for build.nvidia.com{RESET}",
        "",
        f"  {GRAY}Router   {RESET}{route_txt}",
        f"  {GRAY}Folder   {RESET}{WHITE}{short_cwd(cwd)}{RESET}{branch_txt}",
        f"  {GRAY}Session  {RESET}{DIM}{session_id} (auto-saved){RESET}",
        f"  {GRAY}Safety   {RESET}{perm_txt}",
        f"  {GRAY}Tools    {RESET}{DIM}screen · mouse · keyboard · bash · terminal · browser · files{RESET}",
        f"  {GRAY}Help     {RESET}{CYAN}/help{RESET} · {CYAN}/sessions{RESET} · {CYAN}/resume{RESET} · {CYAN}@fast/@smart/@vision/@heavy{RESET}",
    ]
    draw_box(lines, border_color=ORANGE)
    print()


def print_status_rule(router_mode: str, model: str, cwd: Path, tool_count: int, turns: int) -> None:
    w = term_width()
    branch = get_git_branch(cwd)
    loc = short_cwd(cwd) + (f" ({branch})" if branch else "")
    badge = f"⚡{router_mode}" if router_mode == "auto" else router_mode
    left = f"{GRAY}{badge} · {CYAN}{short_model(model)}{GRAY} · {loc}{RESET}"
    right = f"{GRAY}turns:{turns} · tools:{tool_count} · autosaved{RESET}"
    print(f"{GRAY}{'─' * w}{RESET}")
    gap = max(2, w - visible_len(left) - visible_len(right))
    print(f"{left}{' ' * gap}{right}")


def print_sessions_table(sessions: list[dict], current_id: str) -> None:
    if not sessions:
        print(f"{DIM}No saved conversations found yet.{RESET}")
        return
    print(f"\n{BOLD}Saved Conversations:{RESET}")
    for i, s in enumerate(sessions, 1):
        mark = f" {GREEN}*(current){RESET}" if s["id"] == current_id else ""
        dt = s.get("updated_at", "")[:16].replace("T", " ")
        print(
            f"  {CYAN}{i:2d}.{RESET} {WHITE}{s['title']}{RESET}{mark}\n"
            f"      {GRAY}id:{s['id']} · {dt} · {s.get('turns', 0)} turns · {short_cwd(Path(s.get('cwd', '.')))}{RESET}"
        )
    print(f"\n{DIM}Use /resume <number or id> to load a conversation.{RESET}\n")


class Spinner:
    FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, label: str = "Working") -> None:
        self.label = label
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._start = time.monotonic()
        self._active = False

    def start(self, label: str | None = None) -> None:
        if label is not None:
            self.label = label
        if not IS_TTY or self._active:
            return
        self._start = time.monotonic()
        self._stop_event.clear()
        self._active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        idx = 0
        while not self._stop_event.is_set():
            elapsed = time.monotonic() - self._start
            frame = self.FRAMES[idx % len(self.FRAMES)]
            sys.stdout.write(f"\r\033[2K{ORANGE}{frame}{RESET} {DIM}{self.label} ({elapsed:.1f}s){RESET}")
            sys.stdout.flush()
            idx += 1
            time.sleep(0.08)

    def stop(self) -> None:
        if not self._active:
            return
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        sys.stdout.write("\r\033[2K")
        sys.stdout.flush()
        self._active = False


def print_route_badge(tier: str, model: str, reason: str, ms: float) -> None:
    color = {"fast": CYAN, "smart": GREEN, "heavy": ORANGE, "vision": YELLOW}.get(tier, WHITE)
    icon = {"fast": "⚡", "smart": "🧠", "heavy": "🔥", "vision": "👁"}.get(tier, "•")
    print(f"{DIM}{icon} Route [{RESET}{color}{tier}{RESET}{DIM}] → {short_model(model)} ({reason}, {ms:.0f}ms){RESET}")


def format_tool_header(name: str, args: dict) -> str:
    if name == "screen_capture":
        preview = "active window" if args.get("active_window_only") else "full desktop"
    elif name == "screen_info":
        preview = "resolution, cursor & windows"
    elif name == "mouse_control":
        act = args.get("action", "")
        if "x" in args and "y" in args:
            preview = f"{act} ({args['x']}, {args['y']})"
        else:
            preview = f"{act} {args.get('direction', '')}".strip()
    elif name == "keyboard_control":
        act = args.get("action", "")
        preview = f"{act}: {args.get('text') or args.get('keys', '')}"
    elif name == "bash":
        preview = args.get("command", "").replace("\n", " ; ")
    elif name == "open_terminal":
        preview = args.get("command") or args.get("title") or "interactive shell"
    elif name == "terminal_session":
        preview = f"{args.get('action', '')} {args.get('session_id', '')}".strip()
    elif name in ("read_file", "write_file", "edit_file"):
        preview = args.get("path", "")
    elif name == "list_files":
        preview = args.get("path", ".")
    elif name == "grep_search":
        preview = f"/{args.get('pattern', '')}/ in {args.get('path', '.')}"
    elif name in ("browser_open", "web_fetch"):
        preview = args.get("url", "")
    elif name == "web_search":
        preview = args.get("query", "")
    else:
        preview = ", ".join(f"{k}={v}" for k, v in args.items())

    if len(preview) > 68:
        preview = preview[:65] + "…"
    return f"{ORANGE}●{RESET} {BOLD}{name}{RESET}{GRAY}({preview}){RESET}"


def print_tool_result(ok: bool, summary: str, body: str = "", max_lines: int = 12) -> None:
    icon = f"{GREEN}✓{RESET}" if ok else f"{RED}✗{RESET}"
    print(f"  {GRAY}⎿{RESET}  {icon} {summary}")
    if body:
        lines = body.rstrip().splitlines()
        for ln in lines[:max_lines]:
            if len(ln) > 120:
                ln = ln[:117] + "…"
            print(f"     {DIM}{ln}{RESET}")
        if len(lines) > max_lines:
            print(f"     {GRAY}… +{len(lines) - max_lines} more lines{RESET}")


def print_diff_preview(path: str, old_text: str, new_text: str, max_lines: int = 35) -> None:
    diff = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
            n=2,
        )
    )
    if not diff:
        print(f"  {GRAY}⎿  (no text changes){RESET}")
        return
    for ln in diff[:max_lines]:
        if ln.startswith("+") and not ln.startswith("+++"):
            print(f"     {GREEN}{ln}{RESET}")
        elif ln.startswith("-") and not ln.startswith("---"):
            print(f"     {RED}{ln}{RESET}")
        elif ln.startswith("@@"):
            print(f"     {CYAN}{ln}{RESET}")
        else:
            print(f"     {DIM}{ln}{RESET}")
    if len(diff) > max_lines:
        print(f"     {GRAY}… +{len(diff) - max_lines} more diff lines{RESET}")


def ask_permission(action_desc: str) -> str:
    if not sys.stdin.isatty():
        return "no"
    prompt = (
        f"  {YELLOW}⚠ Allow?{RESET} {DIM}{action_desc}{RESET}\n"
        f"  {BOLD}[y]{RESET}es  {BOLD}[n]{RESET}o  {BOLD}[a]{RESET}lways this tool  {BOLD}[Y]{RESET}olo (approve all): "
    )
    while True:
        try:
            ans = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return "no"
        if ans == "Y":
            return "yolo"
        low = ans.lower()
        if low in ("y", "yes", ""):
            return "yes"
        if low in ("n", "no"):
            return "no"
        if low in ("a", "always"):
            return "always_tool"


def format_inline_md(line: str) -> str:
    if not IS_TTY:
        return line
    line = re.sub(r"`([^`]+)`", rf"{CYAN}\1{RESET}", line)
    line = re.sub(r"\*\*([^*]+)\*\*", rf"{BOLD}\1{RESET}", line)
    return line


class StreamMarkdownPrinter:
    def __init__(self) -> None:
        self._buf = ""
        self._in_code = False
        self._started = False

    def feed(self, text: str) -> None:
        if not self._started:
            sys.stdout.write(f"{ORANGE}✻{RESET} ")
            self._started = True
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit_line(line)
        sys.stdout.flush()

    def _emit_line(self, line: str) -> None:
        stripped = line.strip()
        if stripped.startswith("```"):
            if not self._in_code:
                self._in_code = True
                lang = stripped[3:].strip() or "code"
                print(f"{GRAY}┌─ {CYAN}{lang}{GRAY} {'─' * max(10, 44 - len(lang))}{RESET}")
            else:
                self._in_code = False
                print(f"{GRAY}└{'─' * 48}{RESET}")
            return
        if self._in_code:
            print(f"{GRAY}│{RESET} {BG_CODE}{line}{RESET}")
            return
        if line.startswith("### "):
            print(f"{BOLD}{CYAN}{line[4:]}{RESET}")
        elif line.startswith("## "):
            print(f"{BOLD}{ORANGE}{line[3:]}{RESET}")
        elif line.startswith("# "):
            print(f"{BOLD}{WHITE}{line[2:]}{RESET}")
        else:
            print(format_inline_md(line))

    def finish(self) -> None:
        if self._buf:
            self._emit_line(self._buf)
            self._buf = ""
        if self._in_code:
            print(f"{GRAY}└{'─' * 48}{RESET}")
            self._in_code = False
        if self._started:
            sys.stdout.flush()
EOF
