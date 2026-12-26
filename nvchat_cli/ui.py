import difflib
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import threading
import time
import tty
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .usage import fmt_tokens

IS_TTY = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

RESET = "\033[0m" if IS_TTY else ""
BOLD = "\033[1m" if IS_TTY else ""
DIM = "\033[2m" if IS_TTY else ""

# NVIDIA Green signature palette
NV_GREEN = "\033[38;5;118m" if IS_TTY else ""
NV_LIME = "\033[38;5;154m" if IS_TTY else ""
NV_EMERALD = "\033[38;5;40m" if IS_TTY else ""
NV_MINT = "\033[38;5;114m" if IS_TTY else ""
NV_FOREST = "\033[38;5;28m" if IS_TTY else ""
NV_DEEP = "\033[38;5;22m" if IS_TTY else ""

CYAN = "\033[38;5;81m" if IS_TTY else ""
YELLOW = "\033[38;5;221m" if IS_TTY else ""
RED = "\033[38;5;203m" if IS_TTY else ""
GRAY = "\033[38;5;244m" if IS_TTY else ""
DARK_GRAY = "\033[38;5;238m" if IS_TTY else ""
WHITE = "\033[38;5;255m" if IS_TTY else ""
BG_CODE = "\033[48;5;235m" if IS_TTY else ""
BG_SEL = "\033[48;5;22m" if IS_TTY else ""

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
FENCE = "`" * 3

NVIDIA_ASCII_LOGO = [
    r"                            `/............................................\`",
    r"                            ``++++++++++++++++++++++++++++++++++++++++++++``",
    r"                      ....../\...........+++++++++++++++++++++++++++++++++``",
    r"                 ....//.....\/. ........\\...+++++++++++++++++++++++++++++``",
    r"             ...//...+....../\/.\....... ...\\...+++++++++++++++++++++++++``",
    r"          ..//..++..//......\/.+.......\\..  ...\\..++++++++++++++++++++++``",
    r"       ..//..+..//...  ...../\.........+..\\..   ..\\.++++++++++++++++++++``",
    r"     .//..++.//..  ...//....\/........\\..+..\\.    .\\.++++++++++++++++++``",
    r"  ..//.+++.//.  ..//..++..../\....     ..\\.++.\\.    .\\.++++++++++++++++``",
    r"  `..++++`/.   `/..++.//....\/...\\.     /  ++++\`        ++++++++++++++++``",
    r"  \\+++++`\    ``++++`/     ``++++.\\  .//..+++.//    .//.++++++++++++++++``",
    r"   \\+++++\\   `\++++\\     ``++++++\\//.++++.//.   .//.++++..++++++++++++``",
    r"    \\.++++\\   \\.+++\\.   ``+++++++..+++..//.  ..//.++++.//\\..+++++++++``",
    r"     .\\++++\\.  .\\.++.\\. ``+++++++++..//.. ..//..+++..//.  ..\\...+++++``",
    r"       \\.+++.\\.  .\\.++.\\/\........//.. ..//..++++.//..       ..  +++++``",
    r"        .\\.+++.\\.  .\\..++\/........ ...//..+++...//.         ..//.+++++``",
    r"          .\\.+++.\\.. ...\\/\.......//....++...//...      ....//..+++++++``",
    r"            .\\..++..\\...  \/........+.....//...     ....//....++++++++++``",
    r"              ..\\...+....\\/\........//.....   .....//....+++++++++++++++``",
    r"                 ...\\....++\/........ ........//.....++++++++++++++++++++``",
    r"                     .....\\/\.......//.........++++++++++++++++++++++++++``",
    r"                           .\/........++++++++++++++++++++++++++++++++++++``",
    r"                            `\............................................/`",
]


def _color_nv_logo_line(line: str) -> str:
    if not IS_TTY:
        return line
    out: list[str] = []
    for ch in line:
        if ch == "+":
            out.append(f"{NV_GREEN}+")
        elif ch in ("/", "\\", "`"):
            out.append(f"{WHITE}{ch}")
        elif ch == ".":
            out.append(f"{NV_MINT}.")
        else:
            out.append(ch)
    out.append(RESET)
    return "".join(out)


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def visible_len(text: str) -> int:
    return len(strip_ansi(text))


def truncate_ansi(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if visible_len(text) <= max_len:
        return text
    out: list[str] = []
    vis = 0
    pos = 0
    limit = max(1, max_len - 1)
    for m in ANSI_RE.finditer(text):
        chunk = text[pos : m.start()]
        for ch in chunk:
            if vis >= limit:
                out.append("…" + RESET)
                return "".join(out)
            out.append(ch)
            vis += 1
        out.append(m.group(0))
        pos = m.end()
    for ch in text[pos:]:
        if vis >= limit:
            out.append("…" + RESET)
            return "".join(out)
        out.append(ch)
        vis += 1
    return "".join(out)


def full_term_width(default: int = 92) -> int:
    try:
        cols = os.get_terminal_size().columns
    except OSError:
        cols = shutil.get_terminal_size((default, 24)).columns
    return max(50, cols)


def term_width(default: int = 92) -> int:
    cols = full_term_width(default)
    return max(60, min(cols, 114))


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


def draw_box(lines: list[str], border_color: str = NV_EMERALD, title: str = "") -> None:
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
            line = truncate_ansi(line, inner)
            vlen = visible_len(line)
        pad = " " * max(0, inner - vlen)
        print(f"{border_color}│{RESET} {line}{pad} {border_color}│{RESET}")
    print(f"{border_color}╰" + "─" * (w - 2) + f"╯{RESET}")


def _mini_spark_heatmap(daily: dict, days: int = 14) -> str:
    today = date.today()
    vals = [int(daily.get((today - timedelta(days=i)).isoformat(), {}).get("tokens", 0)) for i in range(days - 1, -1, -1)]
    mx = max(vals) if vals else 0
    cells = []
    for v in vals:
        if v <= 0 or mx <= 0:
            cells.append(f"{DARK_GRAY}▪{RESET}")
        else:
            r = v / mx
            if r >= 0.75:
                cells.append(f"{NV_GREEN}■{RESET}")
            elif r >= 0.45:
                cells.append(f"{NV_EMERALD}■{RESET}")
            elif r >= 0.20:
                cells.append(f"{NV_FOREST}■{RESET}")
            else:
                cells.append(f"{NV_DEEP}■{RESET}")
    return "".join(cells)


def print_banner(router_mode: str, tiers: dict[str, str], active_model: str, cwd: Path, perm_mode: str, effort: str, session_id: str, stats: dict, mcp_summary: str = "", skills_count: int = 0) -> None:
    branch = get_git_branch(cwd)
    loc = short_cwd(cwd) + (f" ({branch})" if branch else "")

    if router_mode == "auto":
        route_label = f"Smart Router (✦ {short_model(tiers['fast'])} · {short_model(tiers['smart'])})"
    elif router_mode in ("fast", "smart", "heavy", "vision", "ui"):
        route_label = f"{router_mode.title()} Router ({short_model(tiers[router_mode])})"
    else:
        route_label = f"Manual ({short_model(active_model)})"

    spark = _mini_spark_heatmap(stats.get("daily", {}), days=14)
    today_t = fmt_tokens(stats.get("today_tokens", 0))
    peak_d = fmt_tokens(stats.get("peak_day", ("—", 0))[1])
    streak = stats.get("streak", 0)
    extra = []
    if mcp_summary:
        extra.append(f"mcp:{mcp_summary}")
    if skills_count:
        extra.append(f"skills:{skills_count}")
    extra_txt = (" · " + " · ".join(extra)) if extra else ""

    info_lines = [
        f"{BOLD}{WHITE}nvchat{RESET} {NV_MINT}v{__version__}{RESET} {YELLOW}[BETA]{RESET} {GRAY}· NVIDIA NIM{RESET}",
        f"{GRAY}{route_label}{RESET}",
        f"{GRAY}{loc}{RESET}",
        f"{DARK_GRAY}build.nvidia.com · session {session_id}{extra_txt}{RESET}",
        "",
        f"{GRAY}Tokens:{RESET} {spark} {GRAY}today {NV_GREEN}{today_t}{RESET} · {GRAY}peak/day {NV_LIME}{peak_d}{RESET} · {GRAY}streak {WHITE}{streak}d{RESET}",
        f"{DARK_GRAY}effort:{effort} · mode:{perm_mode} · /skills · /mcp · /ui · /stats · Shift+Q stop AI{RESET}",
    ]

    w = full_term_width()
    logo_width = max(len(ln) for ln in NVIDIA_ASCII_LOGO)
    gap = 4
    avail_right = w - logo_width - gap - 1
    start_row = (len(NVIDIA_ASCII_LOGO) - len(info_lines)) // 2

    print()
    if avail_right >= 32:
        for idx, raw_line in enumerate(NVIDIA_ASCII_LOGO):
            padded_logo = raw_line.ljust(logo_width)
            colored_logo = _color_nv_logo_line(padded_logo)
            info_idx = idx - start_row
            if 0 <= info_idx < len(info_lines):
                right_txt = truncate_ansi(info_lines[info_idx], avail_right)
                print(f"{colored_logo}{' ' * gap}{right_txt}")
            else:
                print(colored_logo)
    else:
        for raw_line in NVIDIA_ASCII_LOGO:
            if len(raw_line) <= w:
                print(_color_nv_logo_line(raw_line))
            else:
                print(_color_nv_logo_line(raw_line[:w]))
        print()
        for ln in info_lines:
            print(f"  {truncate_ansi(ln, w - 3)}")
    print()


def print_stats_dashboard(stats: dict) -> None:
    w = term_width()
    daily = stats.get("daily", {})

    pd_lbl, pd_val = stats["peak_day"]
    pw_lbl, pw_val = stats["peak_week"]
    pm_lbl, pm_val = stats["peak_month"]
    py_lbl, py_val = stats["peak_year"]

    summary_lines = [
        f"{NV_GREEN}{BOLD}◆ Token Usage & Peak Metrics{RESET}  {GRAY}(All-Time: {WHITE}{BOLD}{fmt_tokens(stats['all_time_tokens'])}{RESET}{GRAY} across {stats['all_time_requests']} calls · {stats['active_days']} active days · {NV_GREEN}{stats['streak']}d streak{RESET}{GRAY}){RESET}",
        "",
        f"  {BOLD}{WHITE}Current Windows{RESET}                        {BOLD}{WHITE}All-Time Peaks{RESET}",
        f"  {GRAY}Today      {RESET}{NV_GREEN}{BOLD}{fmt_tokens(stats['today_tokens']):>8}{RESET} {GRAY}({stats['today_requests']} calls){RESET}      {GRAY}Peak Day    {RESET}{NV_LIME}{BOLD}{fmt_tokens(pd_val):>8}{RESET}  {DIM}{pd_lbl}{RESET}",
        f"  {GRAY}This Week  {RESET}{NV_MINT}{fmt_tokens(stats['week_tokens']):>8}{RESET}                 {GRAY}Peak Week   {RESET}{NV_LIME}{BOLD}{fmt_tokens(pw_val):>8}{RESET}  {DIM}{pw_lbl}{RESET}",
        f"  {GRAY}This Month {RESET}{NV_MINT}{fmt_tokens(stats['month_tokens']):>8}{RESET}                 {GRAY}Peak Month  {RESET}{NV_LIME}{BOLD}{fmt_tokens(pm_val):>8}{RESET}  {DIM}{pm_lbl}{RESET}",
        f"  {GRAY}This Year  {RESET}{NV_MINT}{fmt_tokens(stats['year_tokens']):>8}{RESET}                 {GRAY}Peak Year   {RESET}{NV_LIME}{BOLD}{fmt_tokens(py_val):>8}{RESET}  {DIM}{py_lbl}{RESET}",
    ]
    draw_box(summary_lines, border_color=NV_EMERALD)

    weeks = min(52, max(16, (w - 10) // 2))
    today = date.today()
    cur_monday = today - timedelta(days=today.weekday())
    start_date = cur_monday - timedelta(weeks=weeks - 1)

    non_zero = sorted(int(v.get("tokens", 0)) for v in daily.values() if int(v.get("tokens", 0)) > 0)
    if non_zero:
        q1 = non_zero[max(0, int(len(non_zero) * 0.25) - 1)]
        q2 = non_zero[max(0, int(len(non_zero) * 0.50) - 1)]
        q3 = non_zero[max(0, int(len(non_zero) * 0.75) - 1)]
    else:
        q1 = q2 = q3 = 1

    def color_cell(val: int) -> str:
        if val <= 0:
            return f"{DARK_GRAY}▪ {RESET}"
        if val <= q1 and val < q3:
            return f"{NV_DEEP}■ {RESET}"
        if val <= q2 and val < q3:
            return f"{NV_FOREST}■ {RESET}"
        if val <= q3:
            return f"{NV_EMERALD}■ {RESET}"
        return f"{NV_GREEN}■ {RESET}"

    month_chars = [" "] * (weeks * 2)
    last_label_pos = -4
    prev_month = -1
    for col in range(weeks):
        col_date = start_date + timedelta(weeks=col)
        if col == 0 or col_date.month != prev_month:
            pos = col * 2
            if pos - last_label_pos >= 4 and pos + 3 <= len(month_chars):
                month_chars[pos : pos + 3] = list(col_date.strftime("%b"))
                last_label_pos = pos
            prev_month = col_date.month

    heat_lines = [
        f"{NV_GREEN}{BOLD}Token Activity Heatmap{RESET}  {GRAY}({weeks} weeks · {start_date.strftime('%b %d')} → {today.strftime('%b %d, %Y')}){RESET}",
        f"     {GRAY}{''.join(month_chars)}{RESET}",
    ]
    day_labels = {0: "Mon", 2: "Wed", 4: "Fri"}
    for row in range(7):
        lbl = day_labels.get(row, "   ")
        row_cells = []
        for col in range(weeks):
            d = start_date + timedelta(weeks=col, days=row)
            if d > today:
                row_cells.append("  ")
            else:
                val = int(daily.get(d.isoformat(), {}).get("tokens", 0))
                row_cells.append(color_cell(val))
        heat_lines.append(f"  {GRAY}{lbl}{RESET} {''.join(row_cells)}")

    legend = (
        f"  {GRAY}Less {DARK_GRAY}▪ {NV_DEEP}■ {NV_FOREST}■ {NV_EMERALD}■ {NV_GREEN}■{GRAY} More{RESET}"
        f"    {DIM}(max day: {fmt_tokens(pd_val)} tokens){RESET}"
    )
    heat_lines.append("")
    heat_lines.append(legend)
    print()
    draw_box(heat_lines, border_color=NV_FOREST)

    top_models = stats.get("models", [])[:6]
    if top_models:
        max_m = max(v for _, v in top_models) or 1
        bar_w = max(12, min(28, w - 58))
        m_lines = [f"{NV_GREEN}{BOLD}Tokens by Model{RESET}"]
        for m_id, m_tok in top_models:
            filled = max(1, int((m_tok / max_m) * bar_w))
            bar = f"{NV_GREEN}{'█' * filled}{DARK_GRAY}{'░' * (bar_w - filled)}{RESET}"
            name = short_model(m_id)[:32].ljust(32)
            m_lines.append(f"  {WHITE}{name}{RESET} {bar} {NV_LIME}{fmt_tokens(m_tok):>8}{RESET}")
        print()
        draw_box(m_lines, border_color=NV_DEEP)
    print()


def print_sessions_table(sessions: list[dict], current_id: str) -> None:
    if not sessions:
        print(f"{DIM}No saved conversations found yet.{RESET}")
        return
    print(f"\n{NV_GREEN}{BOLD}Saved Conversations:{RESET}")
    for i, s in enumerate(sessions, 1):
        mark = f" {NV_GREEN}*(current){RESET}" if s["id"] == current_id else ""
        dt = s.get("updated_at", "")[:16].replace("T", " ")
        print(
            f"  {NV_LIME}{i:2d}.{RESET} {WHITE}{s['title']}{RESET}{mark}\n"
            f"      {GRAY}id:{s['id']} · {dt} · {s.get('turns', 0)} turns · {short_cwd(Path(s.get('cwd', '.')))}{RESET}"
        )
    print(f"\n{DIM}Use /resume <number or id> to load a conversation.{RESET}\n")


class CancelKeyWatcher:
    """Listens in cbreak mode for Shift+Q ('Q') to cancel AI thinking/streaming immediately."""

    def __init__(self, cancel_event: threading.Event, target_bytes: bytes = b"Q") -> None:
        self.cancel_event = cancel_event
        self.target_bytes = target_bytes
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fd: int | None = None
        self._old_attrs = None

    def __enter__(self) -> threading.Event:
        if not sys.stdin.isatty():
            return self.cancel_event
        try:
            self._fd = sys.stdin.fileno()
            self._old_attrs = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
            self._thread = threading.Thread(target=self._watch, daemon=True)
            self._thread.start()
        except Exception:
            self._fd = None
        return self.cancel_event

    def _watch(self) -> None:
        fd = self._fd
        if fd is None:
            return
        while not self._stop.is_set() and not self.cancel_event.is_set():
            try:
                r, _, _ = select.select([fd], [], [], 0.05)
                if r:
                    data = os.read(fd, 16)
                    if self.target_bytes in data:
                        self.cancel_event.set()
                        break
            except Exception:
                break

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.3)
        if self._fd is not None and self._old_attrs is not None:
            try:
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
            except Exception:
                pass


class Spinner:
    FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, label: str = "Working", hint: str = "Shift+Q to stop") -> None:
        self.label = label
        self.hint = hint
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
            hint_txt = f" {DARK_GRAY}[{self.hint}]{RESET}" if self.hint else ""
            sys.stdout.write(f"\r\033[2K{NV_GREEN}{frame}{RESET} {DIM}{self.label} ({elapsed:.1f}s){RESET}{hint_txt}")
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
    color = {"fast": CYAN, "smart": NV_GREEN, "heavy": NV_LIME, "vision": YELLOW, "ui": NV_MINT}.get(tier, WHITE)
    icon = {"fast": "✦", "smart": "◆", "heavy": "▲", "vision": "◎", "ui": "❖"}.get(tier, "•")
    print(f"{DIM}{icon} Route [{RESET}{color}{tier}{RESET}{DIM}] → {short_model(model)} ({reason}, {ms:.0f}ms){RESET}")


def format_tool_header(name: str, args: dict) -> str:
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        display_name = f"mcp:{parts[1]}/{parts[2]}" if len(parts) == 3 else name
        preview = ", ".join(f"{k}={v}" for k, v in args.items())
        if len(preview) > 60:
            preview = preview[:57] + "…"
        return f"{NV_LIME}●{RESET} {BOLD}{display_name}{RESET}{GRAY}({preview}){RESET}"

    if name == "http_request":
        preview = f"{args.get('method', 'GET')} {args.get('url', '')}"
    elif name == "download_file":
        preview = f"{args.get('url', '')} -> {args.get('dest', '.')}"
    elif name == "system_info":
        preview = args.get("section", "all")
    elif name == "clipboard":
        preview = f"{args.get('action', 'get')}"
    elif name == "notify":
        preview = args.get("title", "")
    elif name == "app_control":
        preview = f"{args.get('action', '')}: {args.get('target', '')}"
    elif name == "screen_capture":
        flags = []
        if args.get("grid"):
            flags.append("grid")
        if args.get("region"):
            flags.append("region")
        flags.append("active window" if args.get("active_window_only") else "desktop")
        preview = ", ".join(flags)
    elif name == "screen_info":
        preview = "resolution, cursor & backends"
    elif name == "screen_analyze":
        preview = args.get("action", "")
        if args.get("template_path"):
            preview += f": {args['template_path']}"
    elif name == "mouse_control":
        act = args.get("action", "")
        if "x" in args and "y" in args:
            preview = f"{act} ({args['x']}, {args['y']})"
        elif "dx" in args or "dy" in args:
            preview = f"{act} ({args.get('dx', 0)}, {args.get('dy', 0)})"
        else:
            preview = f"{act} {args.get('direction', '')}".strip()
    elif name == "keyboard_control":
        preview = f"{args.get('action', '')}: {args.get('text') or args.get('keys', '')}"
    elif name == "moli_server":
        preview = f"{args.get('action', '')} :{args.get('port', 9222)}"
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
    elif name == "web_fetch":
        fmt = args.get("format", "markdown")
        preview = f"[{fmt}] {args.get('url', '')}"
    elif name == "browser_open":
        preview = args.get("url", "")
    elif name == "web_search":
        preview = args.get("query", "")
    else:
        preview = ", ".join(f"{k}={v}" for k, v in args.items())

    if len(preview) > 68:
        preview = preview[:65] + "…"
    return f"{NV_GREEN}●{RESET} {BOLD}{name}{RESET}{GRAY}({preview}){RESET}"


def print_tool_result(ok: bool, summary: str, body: str = "", max_lines: int = 12) -> None:
    icon = f"{NV_GREEN}✓{RESET}" if ok else f"{RED}✗{RESET}"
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
            print(f"     {NV_GREEN}{ln}{RESET}")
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
        f"  {NV_GREEN}{BOLD}[y]{RESET}es  {BOLD}[n]{RESET}o  {BOLD}[a]{RESET}lways this tool  {BOLD}[Y]{RESET}olo (auto mode): "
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
    line = re.sub(r"`([^`]+)`", rf"{NV_LIME}\1{RESET}", line)
    line = re.sub(r"\*\*([^*]+)\*\*", rf"{BOLD}\1{RESET}", line)
    return line


class StreamMarkdownPrinter:
    def __init__(self) -> None:
        self._buf = ""
        self._in_code = False
        self._started = False

    def feed(self, text: str) -> None:
        if not self._started:
            sys.stdout.write(f"{NV_GREEN}●{RESET} ")
            self._started = True
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit_line(line)
        sys.stdout.flush()

    def _emit_line(self, line: str) -> None:
        stripped = line.strip()
        if stripped.startswith(FENCE):
            if not self._in_code:
                self._in_code = True
                lang = stripped[3:].strip() or "code"
                print(f"{NV_FOREST}┌─ {NV_GREEN}{lang}{NV_FOREST} {'─' * max(10, 46 - len(lang))}{RESET}")
            else:
                self._in_code = False
                print(f"{NV_FOREST}└{'─' * 50}{RESET}")
            return
        if self._in_code:
            print(f"{NV_FOREST}│{RESET} {BG_CODE}{line}{RESET}")
            return
        if line.startswith("### "):
            print(f"{BOLD}{NV_MINT}{line[4:]}{RESET}")
        elif line.startswith("## "):
            print(f"{BOLD}{NV_GREEN}{line[3:]}{RESET}")
        elif line.startswith("# "):
            print(f"{BOLD}{NV_LIME}{line[2:]}{RESET}")
        else:
            print(format_inline_md(line))

    def finish(self) -> None:
        if self._buf:
            self._emit_line(self._buf)
            self._buf = ""
        if self._in_code:
            print(f"{NV_FOREST}└{'─' * 50}{RESET}")
            self._in_code = False
        if self._started:
            sys.stdout.flush()import difflib
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import threading
import time
import tty
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .usage import fmt_tokens

IS_TTY = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

RESET = "\033[0m" if IS_TTY else ""
BOLD = "\033[1m" if IS_TTY else ""
DIM = "\033[2m" if IS_TTY else ""

# NVIDIA Green signature palette
NV_GREEN = "\033[38;5;118m" if IS_TTY else ""
NV_LIME = "\033[38;5;154m" if IS_TTY else ""
NV_EMERALD = "\033[38;5;40m" if IS_TTY else ""
NV_MINT = "\033[38;5;114m" if IS_TTY else ""
NV_FOREST = "\033[38;5;28m" if IS_TTY else ""
NV_DEEP = "\033[38;5;22m" if IS_TTY else ""

CYAN = "\033[38;5;81m" if IS_TTY else ""
YELLOW = "\033[38;5;221m" if IS_TTY else ""
RED = "\033[38;5;203m" if IS_TTY else ""
GRAY = "\033[38;5;244m" if IS_TTY else ""
DARK_GRAY = "\033[38;5;238m" if IS_TTY else ""
