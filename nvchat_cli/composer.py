import os
import sys
import termios
import tty
from pathlib import Path

from .config import GLOBAL_SKILLS_DIR
from .ui import (
    BG_SEL,
    BOLD,
    DARK_GRAY,
    GRAY,
    NV_GREEN,
    NV_LIME,
    NV_MINT,
    RESET,
    WHITE,
    YELLOW,
    full_term_width,
    short_model,
    strip_ansi,
)
from .usage import fmt_tokens

IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache"}

SLASH_COMMANDS = [
    ("/skills", "Manage local & global skills: make | import | export | run | list"),
    ("/skill", "Run a saved skill by name: /skill <name> [prompt]"),
    ("/ui", "Audit & improve UI, CSS, layout, or components with top design model"),
    ("/mcp", "Manage local & global MCP servers: add | remove | tools | reload"),
    ("/stats", "Show NVIDIA green token heatmap & peak Day/Week/Month/Year"),
    ("/router", "Set routing mode: auto | fast | smart | ui | vision | heavy | manual"),
    ("/effort", "Set thinking/routing effort: low | medium | high"),
    ("/images", "Toggle image/screenshot mode: on | off"),
    ("/voice", "Manage boot mic wake-word service: install | status | logs | uninstall"),
    ("/status", "Show active router, model, effort, cwd & token counters"),
    ("/doctor", "Check PyAutoGUI, pynput, OpenCV, Moli, Vosk & system package status"),
    ("/sessions", "List auto-saved conversations"),
    ("/resume", "Resume last or numbered saved conversation"),
    ("/model", "Switch active model manually"),
    ("/models", "Browse live build.nvidia.com models"),
    ("/diff", "Show git status & diff summary in current repo"),
    ("/compact", "Compress older conversation turns to save tokens"),
    ("/update", "Pull latest updates, install missing packages, and reload"),
    ("/yolo", "Toggle auto mode (approve all tools automatically)"),
    ("/think", "Toggle reasoning/thinking traces"),
    ("/cd", "Change working directory"),
    ("/save", "Export current conversation to Markdown"),
    ("/clear", "Start a fresh conversation"),
    ("/help", "Show full command & @mention guide"),
    ("/exit", "Exit nvchat"),
]

AT_BUILTINS = [
    ("@skill:", "Attach & run a saved skill: @skill:<name>"),
    ("@ui", "Route this prompt to UI/UX design & frontend tier (mistral-large-4)"),
    ("@fast", "Route this prompt to fast tier (lightning-30b)"),
    ("@smart", "Route this prompt to smart coding/tools tier (super-vl-120b)"),
    ("@vision", "Route this prompt to desktop vision tier (super-vl-120b)"),
    ("@heavy", "Route this prompt to heavy coding tier (mistral-large-4)"),
    ("@screen", "Capture & attach live desktop screenshot to this prompt"),
    ("@git", "Attach git status & diff to this prompt"),
    ("@url:", "Fetch a webpage URL directly into prompt context"),
]


def _scan_workspace_files(cwd: Path, limit: int = 250) -> list[str]:
    files: list[str] = []
    for cur, dirs, filenames in os.walk(cwd):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS)
        rel_dir = Path(cur).relative_to(cwd)
        prefix = "" if str(rel_dir) == "." else f"{rel_dir}/"
        for f in sorted(filenames):
            files.append(f"{prefix}{f}")
            if len(files) >= limit:
                return files
    return files


def _scan_skill_names(cwd: Path) -> list[str]:
    names: set[str] = set()
    for d in (GLOBAL_SKILLS_DIR, cwd / ".nvchat" / "skills"):
        if d.is_dir():
            for item in d.iterdir():
                if item.is_file() and item.suffix.lower() in (".md", ".json"):
                    names.add(item.stem)
                elif item.is_dir():
                    names.add(item.name)
    return sorted(names)


class PromptComposer:
    def __init__(self, history_file: Path) -> None:
        self.history_file = history_file
        self.history: list[str] = self._load_history()

    def _load_history(self) -> list[str]:
        if self.history_file.exists():
            try:
                return [ln for ln in self.history_file.read_text(encoding="utf-8").splitlines() if ln.strip()][-300:]
            except OSError:
                pass
        return []

    def save_history_entry(self, text: str) -> None:
        one_line = " ".join(text.splitlines()).strip()
        if not one_line:
            return
        if not self.history or self.history[-1] != one_line:
            self.history.append(one_line)
        self.history_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.history_file.write_text("\n".join(self.history[-300:]) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _get_suggestions(self, buf: str, cursor: int, cwd: Path, cached_files: list[str], cached_skills: list[str]) -> tuple[str, int, list[tuple[str, str]]]:
        before = buf[:cursor]
        if before.startswith("/") and " " not in before and "\n" not in before:
            q = before.lower()
            matches = [(cmd, desc) for cmd, desc in SLASH_COMMANDS if cmd.startswith(q)]
            return "/", 0, matches[:7]

        last_sep = max(before.rfind(" "), before.rfind("\n"))
        token = before[last_sep + 1 :]
        if token.startswith("@"):
            q = token.lower()
            items: list[tuple[str, str]] = []
            if q.startswith("@skill:"):
                sq = q[7:]
                for sk in cached_skills:
                    if sq in sk.lower():
                        items.append((f"@skill:{sk}", "saved skill"))
            else:
                items.extend((k, d) for k, d in AT_BUILTINS if k.lower().startswith(q))
                for sk in cached_skills:
                    if q[1:] in sk.lower():
                        items.append((f"@skill:{sk}", "saved skill"))
                fq = token[1:].lower()
                for f in cached_files:
                    if fq in f.lower():
                        items.append((f"@{f}", "workspace file"))
                        if len(items) >= 8:
                            break
            return "@", last_sep + 1, items[:7]

        return "", -1, []

    def read(self, cwd: Path, state: dict, on_cycle_mode) -> str:
        if not sys.stdin.isatty():
            return sys.stdin.read()

        cached_files = _scan_workspace_files(cwd)
        cached_skills = _scan_skill_names(cwd)
        buf = ""
        cursor = 0
        hist_idx = len(self.history)
        saved_draft = ""
        sel_idx = 0

        cols = full_term_width()
        eff = state["effort"]
        eff_icon = {"low": "○", "medium": "◐", "high": "●"}.get(eff, "◐")
        top_hint = f"{GRAY}{eff_icon} {eff} · /effort · {short_model(state['active_model'])}{RESET}"
        pad = max(0, cols - len(strip_ansi(top_hint)) - 1)
        sys.stdout.write(f"{' ' * pad}{top_hint}\r\n")
        sys.stdout.flush()

        fd = sys.stdin.fileno()
        old_attrs = termios.tcgetattr(fd)
        drawn = False
        cur_visual_row = 0

        def render() -> None:
            nonlocal drawn, cur_visual_row, sel_idx
            w = full_term_width()
            rule = f"{DARK_GRAY}{'─' * w}{RESET}"

            if drawn:
                if cur_visual_row > 0:
                    sys.stdout.write(f"\033[{cur_visual_row}A")
                sys.stdout.write("\r\033[J")

            _mode_kind, _tok_start, suggestions = self._get_suggestions(buf, cursor, cwd, cached_files, cached_skills)
            if suggestions:
                sel_idx = max(0, min(sel_idx, len(suggestions) - 1))
            else:
                sel_idx = 0

            logic_lines = buf.split("\n")
            prompt_rows: list[str] = []
            if not buf:
                placeholder = f"{DARK_GRAY}Try \"look at my screen\" or /skills or /mcp or /help{RESET}"
                prompt_rows.append(f"{NV_GREEN}{BOLD}❯{RESET} {placeholder}")
            else:
                for i, ln in enumerate(logic_lines):
                    prefix = f"{NV_GREEN}{BOLD}❯{RESET} " if i == 0 else "  "
                    prompt_rows.append(f"{prefix}{WHITE}{ln}{RESET}")

            pm = state["perm_mode"]
            if pm == "auto":
                mode_bar = f"  {YELLOW}▸▸ auto mode on{RESET} {GRAY}(shift+tab to cycle){RESET}"
            elif pm == "auto-edits":
                mode_bar = f"  {NV_LIME}▸▸ accept edits on{RESET} {GRAY}(shift+tab to cycle){RESET}"
            else:
                mode_bar = f"  {NV_MINT}▸ guard mode{RESET} {GRAY}(shift+tab to cycle){RESET}"

            right_bar = (
                f"{GRAY}/ commands · @ mentions · "
                f"sess:{NV_GREEN}{fmt_tokens(state['session_tokens'])}{GRAY} "
                f"today:{NV_LIME}{fmt_tokens(state['today_tokens'])}{RESET}"
            )
            gap = max(2, w - len(strip_ansi(mode_bar)) - len(strip_ansi(right_bar)) - 1)
            status_line = f"{mode_bar}{' ' * gap}{right_bar}"

            out_lines = [rule, *prompt_rows, rule, status_line]

            if suggestions:
                for idx, (val, desc) in enumerate(suggestions):
                    if idx == sel_idx:
                        out_lines.append(f"  {BG_SEL}{NV_GREEN}{BOLD}{val:<24}{RESET}{BG_SEL} {WHITE}{desc[: max(10, w - 30)]}{RESET}")
                    else:
                        out_lines.append(f"  {NV_MINT}{val:<24}{RESET} {GRAY}{desc[: max(10, w - 30)]}{RESET}")

            sys.stdout.write("\r\n".join(out_lines))

            def vis_rows(line_str: str) -> int:
                return 1 + max(0, len(strip_ansi(line_str)) - 1) // w

            total_vis_lines = sum(vis_rows(x) for x in out_lines)
            before = buf[:cursor]
            cur_logic = before.split("\n")
            cur_logic_idx = len(cur_logic) - 1

            rows_above_cursor = vis_rows(rule)
            for j in range(cur_logic_idx):
                rows_above_cursor += vis_rows(f"❯ {logic_lines[j]}")
            rows_above_cursor += (2 + len(cur_logic[-1])) // w
            cursor_col = (2 + len(cur_logic[-1])) % w

            move_up = (total_vis_lines - 1) - rows_above_cursor
            if move_up > 0:
                sys.stdout.write(f"\033[{move_up}A")
            sys.stdout.write(f"\r\033[{cursor_col}C" if cursor_col > 0 else "\r")
            sys.stdout.flush()

            cur_visual_row = rows_above_cursor
            drawn = True

        try:
            tty.setraw(fd)
            render()

            while True:
                raw = os.read(fd, 64)
                if not raw:
                    raise EOFError

                if raw.startswith(b"\x1b"):
                    if raw == b"\x1b[Z":
                        on_cycle_mode()
                        render()
                        continue
                    if raw in (b"\x1b\r", b"\x1b\n"):
                        buf = buf[:cursor] + "\n" + buf[cursor:]
                        cursor += 1
                        render()
                        continue
                    if raw == b"\x1b[A":
                        _, _, sug = self._get_suggestions(buf, cursor, cwd, cached_files, cached_skills)
                        if sug:
                            sel_idx = (sel_idx - 1) % len(sug)
                        elif hist_idx > 0:
                            if hist_idx == len(self.history):
                                saved_draft = buf
                            hist_idx -= 1
                            buf = self.history[hist_idx]
                            cursor = len(buf)
                        render()
                        continue
                    if raw == b"\x1b[B":
                        _, _, sug = self._get_suggestions(buf, cursor, cwd, cached_files, cached_skills)
                        if sug:
                            sel_idx = (sel_idx + 1) % len(sug)
                        elif hist_idx < len(self.history):
                            hist_idx += 1
                            buf = saved_draft if hist_idx == len(self.history) else self.history[hist_idx]
                            cursor = len(buf)
                        render()
                        continue
                    if raw == b"\x1b[D":
                        cursor = max(0, cursor - 1)
                        render()
                        continue
                    if raw == b"\x1b[C":
                        cursor = min(len(buf), cursor + 1)
                        render()
                        continue
                    if raw in (b"\x1b[H", b"\x1bOH", b"\x1b[1~"):
                        cursor = 0
                        render()
                        continue
                    if raw in (b"\x1b[F", b"\x1bOF", b"\x1b[4~"):
                        cursor = len(buf)
                        render()
                        continue
                    if raw == b"\x1b[3~":
                        if cursor < len(buf):
                            buf = buf[:cursor] + buf[cursor + 1 :]
                        render()
                        continue
                    continue

                if raw == b"\x03":
                    if cur_visual_row > 0:
                        sys.stdout.write(f"\033[{cur_visual_row}A")
                    sys.stdout.write("\r\033[J")
                    sys.stdout.flush()
                    raise KeyboardInterrupt

                if raw == b"\x04":
                    if not buf:
                        if cur_visual_row > 0:
                            sys.stdout.write(f"\033[{cur_visual_row}A")
                        sys.stdout.write("\r\033[J")
                        sys.stdout.flush()
                        raise EOFError
                    if cursor < len(buf):
                        buf = buf[:cursor] + buf[cursor + 1 :]
                    render()
                    continue

                if raw == b"\x01":
                    cursor = 0
                    render()
                    continue
                if raw == b"\x05":
                    cursor = len(buf)
                    render()
                    continue
                if raw == b"\x15":
                    buf = buf[cursor:]
                    cursor = 0
                    render()
                    continue
                if raw == b"\x17":
                    left = buf[:cursor].rstrip()
                    sp = max(left.rfind(" "), left.rfind("\n"))
                    new_pos = sp + 1 if sp >= 0 else 0
                    buf = buf[:new_pos] + buf[cursor:]
                    cursor = new_pos
                    render()
                    continue

                if raw == b"\t":
                    _mk, tok_start, sug = self._get_suggestions(buf, cursor, cwd, cached_files, cached_skills)
                    if sug:
                        choice = sug[sel_idx][0]
                        suffix = "" if choice.endswith(":") else " "
                        buf = buf[:tok_start] + choice + suffix + buf[cursor:]
                        cursor = tok_start + len(choice) + len(suffix)
                        sel_idx = 0
                        render()
                    continue

                if raw in (b"\r", b"\n"):
                    if cur_visual_row > 0:
                        sys.stdout.write(f"\033[{cur_visual_row}A")
                    sys.stdout.write("\r\033[J")
                    submitted = buf.strip()
                    if submitted:
                        sys.stdout.write(f"{NV_GREEN}{BOLD}❯{RESET} {WHITE}{submitted}{RESET}\r\n")
                    sys.stdout.flush()
                    if submitted:
                        self.save_history_entry(submitted)
                    return submitted

                if raw in (b"\x7f", b"\x08"):
                    if cursor > 0:
                        buf = buf[: cursor - 1] + buf[cursor:]
                        cursor -= 1
                        sel_idx = 0
                    render()
                    continue

                text = raw.decode("utf-8", errors="ignore")
                text = text.replace("\r\n", "\n").replace("\r", "\n")
                clean_chars = "".join(ch for ch in text if ch == "\n" or ord(ch) >= 32)
                if clean_chars:
                    buf = buf[:cursor] + clean_chars + buf[cursor:]
                    cursor += len(clean_chars)
                    sel_idx = 0
                    render()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
