import json
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

SESSION_DIR = Path("/tmp/nvchat_sessions")
IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".mypy_cache"}

READ_ONLY_TOOLS = {
    "read_file",
    "list_files",
    "grep_search",
    "web_search",
    "web_fetch",
}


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
        clean = [ln for ln in lines if ln]
        return "\n".join(clean)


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
            "name": "bash",
            "description": "Execute a bash command in the current working directory on Linux Mint. Use for git, apt/system inspection, running tests, scripts, etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to execute."},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 60)."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_terminal",
            "description": "Open a new visible Linux Mint desktop terminal window (gnome-terminal, mate-terminal, xfce4-terminal, etc.), optionally running a command inside it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Optional command to run inside the new terminal window."},
                    "cwd": {"type": "string", "description": "Optional working directory."},
                    "keep_open": {"type": "boolean", "description": "Keep terminal open after command finishes (default true)."},
                    "title": {"type": "string", "description": "Optional window title."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "terminal_session",
            "description": "Manage persistent background shell sessions (uses tmux if installed, otherwise background log-backed processes). Great for dev servers, watchers, or multi-step shells.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["start", "send", "read", "list", "kill"],
                        "description": "Session operation.",
                    },
                    "session_id": {"type": "string", "description": "Short alphanumeric session name (e.g. 'devserver')."},
                    "command": {"type": "string", "description": "Command to start with or send to the session."},
                    "lines": {"type": "integer", "description": "Number of recent output lines to read (default 80)."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_open",
            "description": "Open a URL in the user's Linux Mint desktop web browser.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full http:// or https:// URL to open."},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web via DuckDuckGo and return titles, URLs, and snippets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."},
                    "limit": {"type": "integer", "description": "Max results (default 6)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Fetch a web page URL and extract clean readable text and links.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL to fetch."},
                    "render_js": {"type": "boolean", "description": "Try headless Chrome/Chromium DOM dump if installed."},
                },
                "required": ["url"],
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
                    "path": {"type": "string", "description": "File path."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based end line (default 250)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file with new content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "content": {"type": "string", "description": "Full file content."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace an exact substring in a file (must match uniquely).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "old_text": {"type": "string", "description": "Exact existing snippet to replace."},
                    "new_text": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories under a path (skips .git/node_modules/__pycache__).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (default '.')."},
                    "max_depth": {"type": "integer", "description": "Max folder depth (default 3)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_search",
            "description": "Search for a regex or text pattern across files in a directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or text pattern."},
                    "path": {"type": "string", "description": "Directory or file path (default '.')."},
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
        SESSION_DIR.mkdir(parents=True, exist_ok=True)

    def _resolve(self, p: str) -> Path:
        path = Path(p).expanduser()
        return path if path.is_absolute() else (self.cwd / path).resolve()

    def execute(self, name: str, args: dict) -> tuple[bool, str, str]:
        """Returns (ok, summary, detailed_output_for_model)."""
        try:
            fn = getattr(self, f"_tool_{name}", None)
            if not fn:
                return False, f"Unknown tool: {name}", f"Error: unknown tool '{name}'"
            return fn(args)
        except Exception as e:
            return False, f"{type(e).__name__}: {e}", f"Tool error ({name}): {e}"

    def _tool_bash(self, args: dict) -> tuple[bool, str, str]:
        cmd = args["command"]
        timeout = min(int(args.get("timeout", 60)), 300)
        t0 = time.monotonic()
        res = subprocess.run(
            ["bash", "-lc", cmd],
            cwd=str(self.cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        dt = time.monotonic() - t0
        out = ""
        if res.stdout:
            out += res.stdout
        if res.stderr:
            out += ("\n[stderr]\n" if out else "[stderr]\n") + res.stderr
        out = out.strip() or "(no output)"
        if len(out) > 16000:
            out = out[:16000] + "\n...[truncated]..."
        lines = len(out.splitlines())
        ok = res.returncode == 0
        summary = f"exit {res.returncode} · {lines} lines ({dt:.2f}s)"
        return ok, summary, out

    def _tool_open_terminal(self, args: dict) -> tuple[bool, str, str]:
        cmd = (args.get("command") or "").strip()
        target_cwd = str(self._resolve(args.get("cwd", ".")))
        keep_open = args.get("keep_open", True)
        title = args.get("title") or "nvchat terminal"

        shell_cmd = ""
        if cmd:
            shell_cmd = f"{cmd}; exec bash" if keep_open else cmd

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
                argv = build_cmd()
                proc = subprocess.Popen(
                    argv,
                    cwd=target_cwd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True, f"Launched {bin_name} (pid {proc.pid})", f"Opened new {bin_name} window (pid {proc.pid}) in {target_cwd}."

        return False, "No desktop terminal emulator found", "Error: Could not find gnome-terminal, mate-terminal, xfce4-terminal, tilix, kitty, alacritty, or konsole."

    def _tool_terminal_session(self, args: dict) -> tuple[bool, str, str]:
        action = args["action"]
        sid = re.sub(r"[^a-zA-Z0-9_-]", "", args.get("session_id") or "default")
        tmux_name = f"nvchat_{sid}"
        has_tmux = shutil.which("tmux") is not None

        if has_tmux:
            if action == "start":
                cmd = args.get("command") or "bash"
                subprocess.run(["tmux", "kill-session", "-t", tmux_name], capture_output=True)
                res = subprocess.run(
                    ["tmux", "new-session", "-d", "-s", tmux_name, "-c", str(self.cwd), "bash", "-lc", f"{cmd}; exec bash"],
                    capture_output=True,
                    text=True,
                )
                if res.returncode != 0:
                    return False, "tmux start failed", res.stderr.strip()
                time.sleep(0.3)
                cap = subprocess.run(["tmux", "capture-pane", "-t", tmux_name, "-p"], capture_output=True, text=True)
                return True, f"Started tmux session '{sid}'", cap.stdout.strip() or f"Session '{sid}' started."

            if action == "send":
                cmd = args.get("command", "")
                res = subprocess.run(["tmux", "send-keys", "-t", tmux_name, cmd, "C-m"], capture_output=True, text=True)
                if res.returncode != 0:
                    return False, f"Session '{sid}' not found", res.stderr.strip()
                time.sleep(0.4)
                cap = subprocess.run(["tmux", "capture-pane", "-t", tmux_name, "-p"], capture_output=True, text=True)
                return True, f"Sent command to '{sid}'", cap.stdout.strip() or "(sent)"

            if action == "read":
                n = int(args.get("lines", 80))
                res = subprocess.run(["tmux", "capture-pane", "-t", tmux_name, "-p", "-S", f"-{n}"], capture_output=True, text=True)
                if res.returncode != 0:
                    return False, f"Session '{sid}' not found", res.stderr.strip()
                return True, f"Read '{sid}'", res.stdout.strip() or "(empty)"

            if action == "list":
                res = subprocess.run(["tmux", "list-sessions"], capture_output=True, text=True)
                out = "\n".join(ln for ln in res.stdout.splitlines() if "nvchat_" in ln) or "(no active nvchat tmux sessions)"
                return True, "Listed sessions", out

            if action == "kill":
                res = subprocess.run(["tmux", "kill-session", "-t", tmux_name], capture_output=True, text=True)
                return res.returncode == 0, f"Killed '{sid}'", res.stderr.strip() or f"Killed session '{sid}'."

        # Pure-Python background log-backed fallback when tmux is not installed
        log_path = SESSION_DIR / f"{sid}.log"
        if action == "start":
            cmd = args.get("command") or "sleep 3600"
            if sid in self._bg_procs and self._bg_procs[sid]["proc"].poll() is None:
                self._bg_procs[sid]["proc"].terminate()
            fh = open(log_path, "w", encoding="utf-8")
            proc = subprocess.Popen(
                ["bash", "-lc", cmd],
                cwd=str(self.cwd),
                stdin=subprocess.PIPE,
                stdout=fh,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
            self._bg_procs[sid] = {"proc": proc, "log": log_path, "fh": fh}
            time.sleep(0.3)
            out = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            return True, f"Started bg session '{sid}' (pid {proc.pid})", out or f"Started pid {proc.pid}"

        if action == "send":
            entry = self._bg_procs.get(sid)
            if not entry or entry["proc"].poll() is not None:
                return False, f"Session '{sid}' not running", "Session is not active (install tmux for full interactive PTY sessions)."
            entry["proc"].stdin.write(args.get("command", "") + "\n")
            entry["proc"].stdin.flush()
            time.sleep(0.3)
            out = entry["log"].read_text(encoding="utf-8", errors="replace")[-4000:]
            return True, f"Sent input to '{sid}'", out or "(sent)"

        if action == "read":
            if not log_path.exists():
                return False, f"No log for '{sid}'", "Session not found."
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            n = int(args.get("lines", 80))
            return True, f"Read '{sid}'", "\n".join(lines[-n:]) or "(empty)"

        if action == "list":
            rows = []
            for k, v in self._bg_procs.items():
                status = "running" if v["proc"].poll() is None else f"exited({v['proc'].returncode})"
                rows.append(f"{k}: pid={v['proc'].pid} [{status}]")
            return True, "Listed bg sessions", "\n".join(rows) or "(no active background sessions)"

        if action == "kill":
            entry = self._bg_procs.pop(sid, None)
            if not entry:
                return False, f"Session '{sid}' not found", "Not found."
            entry["proc"].terminate()
            entry["fh"].close()
            return True, f"Killed '{sid}'", f"Terminated '{sid}'."

        return False, f"Unknown action: {action}", "Invalid action."

    def _tool_browser_open(self, args: dict) -> tuple[bool, str, str]:
        url = args["url"].strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        for browser in ("xdg-open", "firefox", "google-chrome", "chromium", "brave-browser"):
            if shutil.which(browser):
                proc = subprocess.Popen(
                    [browser, url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True, f"Opened in {browser} (pid {proc.pid})", f"Opened {url} in desktop browser via {browser}."
        return False, "No browser opener found", "Could not find xdg-open or a desktop browser."

    def _tool_web_search(self, args: dict) -> tuple[bool, str, str]:
        query = args["query"].strip()
        limit = min(int(args.get("limit", 6)), 12)
        url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="replace")

        parser = _DuckDuckGoParser()
        parser.feed(html)
        results = parser.results[:limit]
        if not results:
            return True, "0 results", "No search results parsed."
        lines = []
        for i, r in enumerate(results, 1):
            href = r["url"]
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = qs.get("uddg", [href])[0]
            lines.append(f"{i}. {r['title'].strip()}\n   URL: {href}\n   {r['snippet'].strip()}")
        out = "\n\n".join(lines)
        return True, f"Found {len(results)} results", out

    def _tool_web_fetch(self, args: dict) -> tuple[bool, str, str]:
        url = args["url"].strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        html = ""
        if args.get("render_js"):
            for chrome in ("google-chrome", "chromium", "chromium-browser"):
                if shutil.which(chrome):
                    res = subprocess.run(
                        [chrome, "--headless", "--disable-gpu", "--dump-dom", url],
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    if res.returncode == 0 and res.stdout:
                        html = res.stdout
                        break

        if not html:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                ctype = resp.headers.get("Content-Type", "")
                raw = resp.read(500_000).decode("utf-8", errors="replace")
                if "json" in ctype or "text/plain" in ctype:
                    return True, f"Fetched {len(raw)} chars", raw[:14000]
                html = raw

        extractor = _TextExtractor()
        extractor.feed(html)
        text = extractor.get_text()
        links = extractor.links[:15]
        out = text[:12000]
        if links:
            out += "\n\n[Top Links]\n" + "\n".join(f"- {lbl}: {href}" for lbl, href in links)
        return True, f"Fetched {len(text)} chars", out or "(empty page)"

    def _tool_read_file(self, args: dict) -> tuple[bool, str, str]:
        p = self._resolve(args["path"])
        if not p.is_file():
            return False, f"Not found: {p}", f"File does not exist: {p}"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = min(len(lines), int(args.get("end_line", start + 249)))
        numbered = [f"{i:4d} │ {lines[i - 1]}" for i in range(start, end + 1)]
        out = "\n".join(numbered) or "(empty file)"
        return True, f"Read lines {start}-{end} of {len(lines)}", out

    def _tool_write_file(self, args: dict) -> tuple[bool, str, str]:
        p = self._resolve(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        content = args["content"]
        p.write_text(content, encoding="utf-8")
        lines = len(content.splitlines())
        return True, f"Wrote {p.name} ({lines} lines)", f"Successfully wrote {p} ({lines} lines)."

    def _tool_edit_file(self, args: dict) -> tuple[bool, str, str]:
        p = self._resolve(args["path"])
        if not p.is_file():
            return False, f"Not found: {p}", f"File does not exist: {p}"
        raw = p.read_text(encoding="utf-8", errors="replace")
        old_t = args["old_text"]
        new_t = args["new_text"]
        count = raw.count(old_t)
        if count == 0:
            return False, "old_text not found", f"Error: old_text not found in {p}."
        if count > 1:
            return False, f"Ambiguous ({count} matches)", f"Error: old_text matched {count} times; provide more context."
        updated = raw.replace(old_t, new_t, 1)
        p.write_text(updated, encoding="utf-8")
        return True, f"Edited {p.name}", f"Successfully updated {p}."

    def _tool_list_files(self, args: dict) -> tuple[bool, str, str]:
        root = self._resolve(args.get("path", "."))
        max_depth = int(args.get("max_depth", 3))
        if not root.exists():
            return False, f"Not found: {root}", f"Path does not exist: {root}"
        items: list[str] = []
        base_parts = len(root.parts)
        for cur, dirs, files in os.walk(root):
            cur_p = Path(cur)
            depth = len(cur_p.parts) - base_parts
            dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS)
            if depth >= max_depth:
                dirs[:] = []
            rel_dir = cur_p.relative_to(root)
            prefix = "" if str(rel_dir) == "." else f"{rel_dir}/"
            for d in dirs:
                items.append(f"{prefix}{d}/")
            for f in sorted(files):
                items.append(f"{prefix}{f}")
            if len(items) >= 250:
                items.append("...(truncated at 250 entries)")
                break
        return True, f"{len(items)} entries", "\n".join(items) or "(empty directory)"

    def _tool_grep_search(self, args: dict) -> tuple[bool, str, str]:
        pattern = args["pattern"]
        root = self._resolve(args.get("path", "."))
        if shutil.which("rg"):
            res = subprocess.run(
                ["rg", "-n", "--max-count", "80", pattern, str(root)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            out = res.stdout.strip() or "(no matches)"
            return True, f"{len(out.splitlines())} matches" if out != "(no matches)" else "0 matches", out[:12000]

        rx = re.compile(pattern)
        hits: list[str] = []
        files_to_scan = [root] if root.is_file() else []
        if root.is_dir():
            for cur, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                for f in files:
                    files_to_scan.append(Path(cur) / f)
        for fp in files_to_scan:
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
        out = "\n".join(hits) or "(no matches)"
        return True, f"{len(hits)} matches", out
      
