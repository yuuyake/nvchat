import json
import os
import queue
import re
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .config import GLOBAL_MCP_FILE
from .ui import BOLD, DIM, GRAY, NV_EMERALD, NV_GREEN, NV_LIME, NV_MINT, RED, RESET, YELLOW, draw_box

PROTOCOL_VERSION = "2024-11-05"
ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_str(val: str) -> str:
    return ENV_VAR_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), val)


def _safe_ident(raw: str, max_len: int = 26) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", raw).strip("_")
    return (cleaned or "item")[:max_len]


def _read_mcp_file(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers", data if isinstance(data, dict) else {})
        if isinstance(servers, dict):
            return {k: v for k, v in servers.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _write_mcp_file(path: Path, servers: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(existing, dict):
                existing = {}
        except Exception:
            existing = {}
    existing["mcpServers"] = servers
    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")


def local_mcp_candidates(cwd: Path) -> list[Path]:
    return [cwd / ".mcp.json", cwd / ".nvchat" / "mcp.json"]


def resolve_local_mcp_file(cwd: Path) -> Path:
    for cand in local_mcp_candidates(cwd):
        if cand.is_file():
            return cand
    return cwd / ".mcp.json"


class _StdioMCPTransport:
    def __init__(self, name: str, cfg: dict, cwd: Path) -> None:
        self.name = name
        self.cfg = cfg
        self.cwd = cwd
        self.proc: subprocess.Popen | None = None
        self._next_id = 1
        self._lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._stderr_lines: list[str] = []

    def start(self, timeout: float = 10.0) -> None:
        cmd = self.cfg.get("command")
        if not cmd:
            raise RuntimeError("Missing 'command' in stdio MCP config")
        args = [_expand_env_str(str(a)) for a in (self.cfg.get("args") or [])]
        env = dict(os.environ)
        for k, v in (self.cfg.get("env") or {}).items():
            env[str(k)] = _expand_env_str(str(v))
        run_cwd = str(self.cfg.get("cwd") or self.cwd)

        self.proc = subprocess.Popen(
            [str(cmd), *args],
            cwd=run_cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            start_new_session=True,
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

        self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "nvchat", "version": __version__},
            },
            timeout=timeout,
        )
        self.notify("notifications/initialized", {})

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg_id = msg.get("id")
            if msg_id is not None:
                with self._lock:
                    q = self._pending.get(msg_id)
                if q:
                    q.put(msg)

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for raw in self.proc.stderr:
            ln = raw.strip()
            if ln:
                self._stderr_lines.append(ln)
                if len(self._stderr_lines) > 25:
                    self._stderr_lines.pop(0)

    def notify(self, method: str, params: dict | None = None) -> None:
        if not self.proc or self.proc.poll() is not None or not self.proc.stdin:
            return
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        with self._lock:
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        if not self.proc or self.proc.poll() is not None or not self.proc.stdin:
            tail = " | ".join(self._stderr_lines[-3:])
            raise RuntimeError(f"MCP process exited ({tail or 'no stderr'})")

        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            q: queue.Queue = queue.Queue(maxsize=1)
            self._pending[req_id] = q
            payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()

        try:
            resp = q.get(timeout=timeout)
        except queue.Empty as e:
            tail = " | ".join(self._stderr_lines[-3:])
            raise RuntimeError(f"MCP '{self.name}' timed out on {method} ({tail or 'no stderr'})") from e
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

        if "error" in resp and resp["error"]:
            err = resp["error"]
            raise RuntimeError(err.get("message") or str(err))
        return resp.get("result") or {}

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None


class _HttpMCPTransport:
    def __init__(self, name: str, cfg: dict) -> None:
        self.name = name
        self.url = _expand_env_str(str(cfg.get("url") or "")).strip()
        self.headers = {str(k): _expand_env_str(str(v)) for k, v in (cfg.get("headers") or {}).items()}
        self._next_id = 1
        self._lock = threading.Lock()
        self._session_id: str | None = None

    def start(self, timeout: float = 10.0) -> None:
        if not self.url:
            raise RuntimeError("Missing 'url' in HTTP MCP config")
        self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "nvchat", "version": __version__},
            },
            timeout=timeout,
        )
        self.notify("notifications/initialized", {})

    def _post(self, payload: dict, timeout: float) -> dict | None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "nvchat-mcp/1.0",
            **self.headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    self._session_id = sid
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return None
                if "text/event-stream" in ctype or raw.startswith("data:") or raw.startswith("event:"):
                    req_id = payload.get("id")
                    last_json = None
                    for ln in raw.splitlines():
                        ln = ln.strip()
                        if not ln.startswith("data:"):
                            continue
                        d = ln[5:].strip()
                        if not d or d == "[DONE]":
                            continue
                        try:
                            obj = json.loads(d)
                            last_json = obj
                            if req_id is not None and obj.get("id") == req_id:
                                return obj
                        except json.JSONDecodeError:
                            continue
                    return last_json
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Network error: {e.reason}") from e

    def notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._post(payload, timeout=5.0)
        except Exception:
            pass

    def request(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
        payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        resp = self._post(payload, timeout=timeout) or {}
        if "error" in resp and resp["error"]:
            err = resp["error"]
            raise RuntimeError(err.get("message") or str(err))
        return resp.get("result") or {}

    def close(self) -> None:
        pass


class MCPManager:
    """Manages global (~/.config/nvchat/mcp.json) and local (.mcp.json / .nvchat/mcp.json) MCP servers."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd
        self.servers: dict[str, dict] = {}
        self._tool_map: dict[str, dict] = {}
        self.pending_image: dict | None = None

    def configured_count(self) -> int:
        g = _read_mcp_file(GLOBAL_MCP_FILE)
        l: dict[str, dict] = {}
        for cand in local_mcp_candidates(self.cwd):
            l.update(_read_mcp_file(cand))
        merged = {**g, **l}
        return sum(1 for v in merged.values() if not v.get("disabled"))

    def reload(self, cwd: Path | None = None) -> None:
        self.close_all()
        if cwd is not None:
            self.cwd = cwd

        merged: dict[str, tuple[str, dict]] = {}
        for name, cfg in _read_mcp_file(GLOBAL_MCP_FILE).items():
            merged[name] = ("global", cfg)
        for cand in local_mcp_candidates(self.cwd):
            for name, cfg in _read_mcp_file(cand).items():
                merged[name] = ("local", cfg)

        for name, (scope, cfg) in merged.items():
            kind = "http" if (cfg.get("url") or cfg.get("type") in ("http", "sse", "streamable-http")) else "stdio"
            entry = {
                "name": name,
                "scope": scope,
                "type": kind,
                "cfg": cfg,
                "disabled": bool(cfg.get("disabled", False)),
                "connected": False,
                "error": "",
                "transport": None,
                "tools": [],
            }
            self.servers[name] = entry
            if entry["disabled"]:
                continue
            self._connect_entry(entry)

    def _connect_entry(self, entry: dict) -> None:
        name = entry["name"]
        cfg = entry["cfg"]
        try:
            if entry["type"] == "http":
                tr = _HttpMCPTransport(name, cfg)
            else:
                tr = _StdioMCPTransport(name, cfg, self.cwd)
            tr.start(timeout=10.0)
            res = tr.request("tools/list", {}, timeout=12.0)
            raw_tools = res.get("tools") or []
            entry["transport"] = tr
            entry["connected"] = True
            entry["error"] = ""
            entry["tools"] = raw_tools
            for t in raw_tools:
                orig_name = t.get("name", "")
                if not orig_name:
                    continue
                fn_name = f"mcp__{_safe_ident(name, 20)}__{_safe_ident(orig_name, 34)}"
                # Disambiguate if truncated names collide
                while fn_name in self._tool_map:
                    fn_name = fn_name[:58] + f"_{len(self._tool_map)}"
                schema = dict(t.get("inputSchema") or {"type": "object", "properties": {}})
                schema.setdefault("type", "object")
                schema.setdefault("properties", {})
                annotations = t.get("annotations") or {}
                self._tool_map[fn_name] = {
                    "server": name,
                    "orig_name": orig_name,
                    "description": t.get("description") or f"MCP tool '{orig_name}' from server '{name}'.",
                    "parameters": schema,
                    "read_only": bool(annotations.get("readOnlyHint", False)),
                }
        except Exception as e:
            entry["connected"] = False
            entry["error"] = str(e)

    def get_tool_definitions(self) -> list[dict]:
        defs: list[dict] = []
        for fn_name, meta in self._tool_map.items():
            defs.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn_name,
                        "description": f"[MCP:{meta['server']}] {meta['description']}",
                        "parameters": meta["parameters"],
                    },
                }
            )
        return defs

    def is_read_only(self, fn_name: str) -> bool:
        meta = self._tool_map.get(fn_name)
        return bool(meta and meta.get("read_only"))

    def call_tool(self, fn_name: str, args: dict) -> tuple[bool, str, str]:
        self.pending_image = None
        meta = self._tool_map.get(fn_name)
        if not meta:
            return False, f"Unknown MCP tool: {fn_name}", f"MCP tool '{fn_name}' is not connected."
        entry = self.servers.get(meta["server"])
        if not entry or not entry.get("connected") or not entry.get("transport"):
            return False, f"Server '{meta['server']}' disconnected", "MCP server is not connected."

        tr = entry["transport"]
        try:
            res = tr.request("tools/call", {"name": meta["orig_name"], "arguments": args}, timeout=60.0)
        except Exception as e:
            return False, f"MCP error: {e}", f"MCP tool '{meta['orig_name']}' failed: {e}"

        is_err = bool(res.get("isError", False))
        content = res.get("content") or []
        text_parts: list[str] = []
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    text_parts.append(str(item))
                    continue
                itype = item.get("type")
                if itype == "text":
                    text_parts.append(item.get("text", ""))
                elif itype == "image" and item.get("data"):
                    mime = item.get("mimeType") or "image/png"
                    self.pending_image = {"url": f"data:{mime};base64,{item['data']}", "path": f"mcp:{meta['orig_name']}", "width": 0, "height": 0}
                    text_parts.append(f"[MCP image returned ({mime})]")
                elif itype == "resource":
                    r = item.get("resource") or {}
                    text_parts.append(r.get("text") or json.dumps(r))
                else:
                    text_parts.append(json.dumps(item))
        else:
            text_parts.append(json.dumps(res))

        out = "\n".join(p for p in text_parts if p).strip() or "(empty MCP result)"
        if len(out) > 16000:
            out = out[:16000] + "\n...[truncated]..."
        lines = len(out.splitlines())
        summary = f"MCP:{meta['server']}/{meta['orig_name']} ({lines} lines)"
        return (not is_err), summary, out

    def add_server(self, name: str, target: str, args: list[str], local: bool = False) -> None:
        path = resolve_local_mcp_file(self.cwd) if local else GLOBAL_MCP_FILE
        servers = _read_mcp_file(path)
        if target.startswith(("http://", "https://")):
            servers[name] = {"type": "http", "url": target}
        else:
            servers[name] = {"command": target, "args": args}
        _write_mcp_file(path, servers)
        scope = "local" if local else "global"
        print(f"{NV_GREEN}Added {scope} MCP server '{name}' to {path}{RESET}")
        self.reload()

    def remove_server(self, name: str, local: bool | None = None) -> bool:
        removed = False
        targets = []
        if local is True:
            targets = local_mcp_candidates(self.cwd)
        elif local is False:
            targets = [GLOBAL_MCP_FILE]
        else:
            targets = [*local_mcp_candidates(self.cwd), GLOBAL_MCP_FILE]

        for p in targets:
            servers = _read_mcp_file(p)
            if name in servers:
                del servers[name]
                _write_mcp_file(p, servers)
                print(f"{NV_GREEN}Removed '{name}' from {p}{RESET}")
                removed = True
        if removed:
            self.reload()
        return removed

    def set_enabled(self, name: str, enabled: bool) -> bool:
        updated = False
        for p in [*local_mcp_candidates(self.cwd), GLOBAL_MCP_FILE]:
            servers = _read_mcp_file(p)
            if name in servers:
                if enabled:
                    servers[name].pop("disabled", None)
                else:
                    servers[name]["disabled"] = True
                _write_mcp_file(p, servers)
                updated = True
        if updated:
            self.reload()
        return updated

    def summary_text(self) -> str:
        if not self.servers:
            return ""
        up = sum(1 for s in self.servers.values() if s["connected"])
        return f"{up}/{len(self.servers)} servers ({len(self._tool_map)} tools)"

    def print_status(self) -> None:
        local_path = resolve_local_mcp_file(self.cwd)
        lines = [
            f"{NV_GREEN}{BOLD}◆ MCP Servers (Local & Global){RESET}",
            f"  {GRAY}Global file  {RESET}{DIM}{GLOBAL_MCP_FILE}{RESET}",
            f"  {GRAY}Local file   {RESET}{DIM}{local_path}{RESET}",
            "",
        ]
        if not self.servers:
            lines.append(f"  {DIM}No MCP servers configured yet.{RESET}")
            lines.append(f"  {GRAY}Add global: {NV_MINT}/mcp add fs npx -y @modelcontextprotocol/server-filesystem ~{RESET}")
            lines.append(f"  {GRAY}Add local:  {NV_MINT}/mcp add --local docs https://mcp.context7.com/mcp{RESET}")
        else:
            for name, entry in self.servers.items():
                scope_badge = f"{NV_LIME}[{entry['scope']}]{RESET}"
                if entry["disabled"]:
                    st = f"{YELLOW}disabled{RESET}"
                elif entry["connected"]:
                    st = f"{NV_GREEN}✓ connected · {len(entry['tools'])} tools{RESET}"
                else:
                    st = f"{RED}✗ {entry['error'][:54]}{RESET}"
                lines.append(f"  {BOLD}{name:<18}{RESET} {scope_badge} {GRAY}{entry['type']:<5}{RESET} {st}")
        draw_box(lines, border_color=NV_EMERALD)
        print()

    def print_tools(self, server_filter: str = "") -> None:
        shown = 0
        for fn_name, meta in self._tool_map.items():
            if server_filter and server_filter.lower() not in meta["server"].lower():
                continue
            ro = f" {DIM}[read-only]{RESET}" if meta["read_only"] else ""
            print(f"  {NV_MINT}{meta['server']}/{meta['orig_name']}{RESET}{ro}  {GRAY}({fn_name}){RESET}")
            print(f"    {DIM}{meta['description'][:100]}{RESET}")
            shown += 1
        if shown == 0:
            print(f"{DIM}No matching MCP tools connected.{RESET}")
        else:
            print(f"{DIM}({shown} MCP tools){RESET}\n")

    def close_all(self) -> None:
        for entry in self.servers.values():
            tr = entry.get("transport")
            if tr:
                tr.close()
        self.servers.clear()
        self._tool_map.clear()
