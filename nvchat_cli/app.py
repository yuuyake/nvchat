import argparse
import getpass
import inspect
import json
import os
import platform
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from .client import chat_completion, fetch_models
from .composer import PromptComposer
from .config import BASE_URL, CONFIG_DIR, HISTORY_FILE, get_api_key, get_tiers, load_config, save_config
from .deps import ensure_dependencies, print_doctor_report
from .mcp import MCPManager
from .router import SmartRouter
from .skills import SkillManager
from .storage import delete_session, list_sessions, load_session, new_session_id, save_session
from .subagents import SUBAGENT_TOOL_DEF, execute_subagents
from .tools import READ_ONLY_TOOLS, TOOL_DEFINITIONS, ToolExecutor
from .ui import (
    BOLD,
    DIM,
    GRAY,
    NV_EMERALD,
    NV_GREEN,
    NV_LIME,
    NV_MINT,
    RED,
    RESET,
    YELLOW,
    CancelKeyWatcher,
    Spinner,
    StreamMarkdownPrinter,
    ask_permission,
    draw_box,
    format_tool_header,
    print_banner,
    print_diff_preview,
    print_route_badge,
    print_sessions_table,
    print_stats_dashboard,
    print_tool_result,
    short_cwd,
    short_model,
)
from .updater import REPO_DIR, run_update
from .usage import compute_stats, fmt_tokens, record_usage
from .voice import (
    install_voice_service,
    print_voice_logs,
    print_voice_status,
    run_voice_listener,
    uninstall_voice_service,
)

EDIT_TOOLS = {"write_file", "edit_file"}
PERM_MODES = ("guard", "auto-edits", "auto")
MAX_TOOL_STEPS = 64
DISABLE_IMAGES_RE = re.compile(r"\b(stop viewing images|no images|disable images|without images)\b", re.IGNORECASE)

UI_IMPROVE_TEMPLATE = """UI/UX IMPROVEMENT MODE:
User request: {goal}

Instructions:
1. Inspect the workspace UI files (`list_files`, `read_file`) or target URL (`web_fetch(format='html')` / `'semantic_tree'`) first—never guess file paths or styles.
2. Check for broken CSS/asset links, layout/overflow/alignment bugs, color contrast, spacing/typography hierarchy, responsive sizing, and interactive hover/focus states.
3. Apply clean, high-craft surgical edits (`edit_file` / `write_file`) preserving existing functionality while visibly upgrading visual polish and usability.
4. Verify your changes (e.g. check HTML/CSS references or test localhost if running) and summarize what improved."""

AGENT_SYSTEM_PROMPT = """You are nvchat, a capable autonomous desktop, terminal, internet, and coding AI with full direct access to the user's local machine.

MACHINE & ENVIRONMENT:
- System: {os_name} | Host: {hostname} | User: {username} | Home: {home_dir}
- Display/Session: {display_info}
- Current working directory: {cwd}

PERMISSION MODE ({perm_mode_upper}):
{perm_guidance}

FULL MACHINE & INTERNET CAPABILITIES:
- Parallel Subagents (`spawn_subagents`): Summon up to 6 parallel subagents across build.nvidia.com models (`fast`, `smart`, `ui`, `heavy`, or specific model IDs) to inspect files, search the web, check system state, or draft parts concurrently and finish large tasks much faster!
- Internet & APIs (`web_search`, `web_fetch`, `http_request`, `download_file`, `moli_server`, `browser_open`): Search the live internet, render JS/SPAs via Moli (Markdown/semantic_tree/HTML/screenshots), call any REST/JSON/HTTP API (`GET/POST/PUT/PATCH/DELETE`), download files straight to disk, run CDP/WebDriver automation, or open URLs in the desktop browser.
- Shell & System (`bash`, `open_terminal`, `terminal_session`, `system_info`): Full shell access anywhere on the machine (`cwd` & `background=True` for servers/daemons), plus deep hardware/CPU/RAM/disk/battery/GPU/port/process/service inspection.
- Desktop Control (`app_control`, `clipboard`, `notify`, `screen_capture`, `screen_info`, `screen_analyze`, `mouse_control`, `keyboard_control`): Launch/focus/close desktop apps, read/write the clipboard, send notifications, and control mouse/keyboard via PyAutoGUI, pynput, and OpenCV.
- Filesystem (`read_file`, `write_file`, `edit_file`, `list_files`, `grep_search`): Read, create, edit, and search files anywhere on the machine.
- MCP Servers: {mcp_note}

CRITICAL OPERATING RULES:
- ACT FIRST: Run tools directly instead of telling the user to run commands or check websites manually.
- Use `spawn_subagents` (default `tier='fast'`, `read_only=true`) whenever a task has 2+ independent searches, module inspections, or research tracks to speed up execution.
- Keep internal thinking SHORT and decisive; never repeat yourself inside thinking.
- NEVER rewrite huge files from memory when modifying an existing file—use surgical `edit_file` or a short `bash`/Python script.
- NEVER run `xdotool`, `scrot`, or `import` via `bash`. Use `screen_capture`, `screen_analyze`, `mouse_control`, `keyboard_control`, and `app_control`.
- {vision_note}"""


def _build_sys_prompt(cwd: Path, perm_mode: str = "guard", images_enabled: bool = True, mcp_summary: str = "") -> str:
    try:
        username = getpass.getuser()
    except Exception:
        username = os.environ.get("USER", "user")

    session_type = os.environ.get("XDG_SESSION_TYPE", "native")
    display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or "headless/none"

    if perm_mode == "auto":
        perm_guidance = (
            "YOLO / AUTO MODE IS ON: Every tool call executes IMMEDIATELY without confirmation. "
            "Work autonomously end-to-end across the machine and internet."
        )
    elif perm_mode == "auto-edits":
        perm_guidance = (
            "AUTO-EDITS MODE: Read-only tools and file writes/edits run automatically; "
            "commands, HTTP requests, and GUI actions ask quick approval."
        )
    else:
        perm_guidance = (
            "GUARD MODE: Read-only tools run automatically; side-effect tools prompt for [y/a/Y(yolo)] approval. "
            "Invoke tools directly rather than telling the user to run commands."
        )

    vision_note = (
        "Call `screen_capture` (with `grid=true` for small targets) before clicking GUI windows."
        if images_enabled
        else "IMAGE INPUTS ARE DISABLED (use `bash`, `read_file`, `http_request`, `web_fetch(format='html'/'markdown')`, `system_info`, and `screen_analyze` instead — do NOT request screenshots)."
    )
    mcp_note = f"Connected ({mcp_summary}); call `mcp__*` tools whenever relevant." if mcp_summary else "None currently connected."

    return AGENT_SYSTEM_PROMPT.format(
        os_name=f"{platform.system()} {platform.release()} ({platform.machine()})",
        hostname=socket.gethostname(),
        username=username,
        home_dir=str(Path.home()),
        display_info=f"{session_type} (display={display})",
        cwd=str(cwd),
        perm_mode_upper=perm_mode.upper(),
        perm_guidance=perm_guidance,
        mcp_note=mcp_note,
        vision_note=vision_note,
    )


def print_help() -> None:
    print(
        f"""
{NV_GREEN}{BOLD}Slash Commands (type / for live autocomplete):{RESET}
  {NV_MINT}/skills [make|import|export|show|run|rm]{RESET} Manage local & global reusable skills
  {NV_MINT}/skill <name> [prompt]{RESET}                 Run a saved skill immediately
  {NV_MINT}/ui [file|url|goal]{RESET}                    Audit & improve UI, CSS & layout using top design model
  {NV_MINT}/mcp [add|remove|tools|reload|...]{RESET}     Manage local & global MCP servers
  {NV_MINT}/stats{RESET} or {NV_MINT}/heatmap{RESET}                    Token heatmap & peak Day/Week/Month/Year
  {NV_MINT}/router [auto|fast|smart|ui|vision|heavy|manual]{RESET}  Set routing mode
  {NV_MINT}/effort [low|medium|high]{RESET}              Set reasoning & router effort level
  {NV_MINT}/images [on|off]{RESET}                       Toggle image/screenshot attachments
  {NV_MINT}/voice [install|status|logs|uninstall]{RESET}   Manage boot mic wake-word ('nvidia') service
  {NV_MINT}/status{RESET}                                Show active mode, tiers, folder & tokens
  {NV_MINT}/doctor{RESET}                                Check PyAutoGUI, pynput, OpenCV, Moli, Vosk & system tools
  {NV_MINT}/diff{RESET}                                  Show git status & diff summary
  {NV_MINT}/compact{RESET}                               Compress older turns to save tokens
  {NV_MINT}/update [--force]{RESET}                      Pull latest updates, install missing pkgs & reload
  {NV_MINT}/sessions{RESET}                              List auto-saved conversations
  {NV_MINT}/resume [num|id]{RESET}                       Resume last (or chosen) conversation
  {NV_MINT}/delete <num|id>{RESET}                       Delete a saved conversation
  {NV_MINT}/save [file.md]{RESET}                        Export conversation to Markdown
  {NV_MINT}/models [filter]{RESET}                       List live build.nvidia.com models
  {NV_MINT}/model <id>{RESET}                            Switch manual model (auto-resolves short names)
  {NV_MINT}/yolo{RESET}                                  Toggle auto mode (approve all tools)
  {NV_MINT}/think{RESET}                                 Toggle reasoning traces
  {NV_MINT}/cd <path>{RESET}                             Change working directory (reloads local MCPs)
  {NV_MINT}/clear{RESET}                                 Start a fresh conversation
  {NV_MINT}/exit{RESET} or {NV_MINT}Ctrl+D{RESET}                        Quit

{NV_GREEN}{BOLD}@ Commands (type @ for live autocomplete):{RESET}
  {NV_MINT}@skill:<name>{RESET}                          Attach & run a saved skill
  {NV_MINT}@ui{RESET} / {NV_MINT}@fast{RESET} / {NV_MINT}@smart{RESET} / {NV_MINT}@vision{RESET} / {NV_MINT}@heavy{RESET}  Force a tier for this message
  {NV_MINT}@screen{RESET}                                Auto-capture & attach desktop screenshot
  {NV_MINT}@git{RESET}                                   Attach git status & diff into prompt
  {NV_MINT}@<filepath>{RESET}                            Attach a local file directly into prompt
  {NV_MINT}@url:<https://...>{RESET}                     Fetch & attach webpage text (via Moli) into prompt

{DIM}Shortcuts: Shift+Tab cycles guard -> auto-edits -> auto mode | Shift+Q stops AI & subagents.{RESET}
"""
    )


def handle_mcp_command(arg: str, mcp: MCPManager) -> None:
    if not arg or arg.strip() in ("list", "status"):
        mcp.print_status()
        return

    try:
        parts = shlex.split(arg)
    except ValueError as e:
        print(f"{RED}Invalid syntax:{RESET} {e}")
        return

    sub = parts[0].lower()
    rest = parts[1:]

    if sub == "reload":
        sp = Spinner("Reloading MCP servers", hint="")
        sp.start()
        mcp.reload()
        sp.stop()
        mcp.print_status()
    elif sub == "tools":
        mcp.print_tools(rest[0] if rest else "")
    elif sub == "add":
        local = False
        cleaned: list[str] = []
        for p in rest:
            if p in ("--local", "-l"):
                local = True
            elif p in ("--global", "-g"):
                local = False
            else:
                cleaned.append(p)
        if len(cleaned) < 2:
            print(f"{YELLOW}Usage: /mcp add [--local|--global] <name> <command_or_url> [args...]{RESET}")
            return
        mcp.add_server(cleaned[0], cleaned[1], cleaned[2:], local=local)
        mcp.print_status()
    elif sub in ("remove", "rm", "delete"):
        local: bool | None = None
        cleaned = []
        for p in rest:
            if p in ("--local", "-l"):
                local = True
            elif p in ("--global", "-g"):
                local = False
            else:
                cleaned.append(p)
        if not cleaned:
            print(f"{YELLOW}Usage: /mcp remove [--local|--global] <name>{RESET}")
            return
        if not mcp.remove_server(cleaned[0], local=local):
            print(f"{RED}MCP server '{cleaned[0]}' not found.{RESET}")
    elif sub in ("enable", "disable"):
        if not rest:
            print(f"{YELLOW}Usage: /mcp {sub} <name>{RESET}")
            return
        if mcp.set_enabled(rest[0], enabled=(sub == "enable")):
            mcp.print_status()
        else:
            print(f"{RED}MCP server '{rest[0]}' not found.{RESET}")
    else:
        print(
            f"{YELLOW}MCP subcommands:{RESET} /mcp | /mcp add [--local] <name> <cmd|url> [args] | "
            f"/mcp remove <name> | /mcp enable|disable <name> | /mcp tools | /mcp reload"
        )


def handle_skills_command(arg: str, skills_mgr: SkillManager) -> tuple[dict | None, str]:
    if not arg or arg.strip() == "list":
        skills_mgr.print_skills()
        return None, ""

    try:
        parts = shlex.split(arg)
    except ValueError as e:
        print(f"{RED}Invalid syntax:{RESET} {e}")
        return None, ""

    sub = parts[0].lower()
    rest = parts[1:]

    if sub in ("make", "create", "new"):
        local = False
        cleaned: list[str] = []
        for p in rest:
            if p in ("--local", "-l"):
                local = True
            elif p in ("--global", "-g"):
                local = False
            else:
                cleaned.append(p)
        if len(cleaned) >= 2:
            out = skills_mgr.create_skill(cleaned[0], " ".join(cleaned[1:]), local=local)
            print(f"{NV_GREEN}✓ Created skill '{cleaned[0]}' -> {out}{RESET}")
        else:
            skills_mgr.make_interactive(cleaned[0] if cleaned else "", local=local)
        return None, ""

    if sub == "import":
        local = False
        custom_name = ""
        src_parts: list[str] = []
        i = 0
        while i < len(rest):
            if rest[i] in ("--local", "-l"):
                local = True
            elif rest[i] in ("--global", "-g"):
                local = False
            elif rest[i] in ("--name", "-n") and i + 1 < len(rest):
                custom_name = rest[i + 1]
                i += 1
            else:
                src_parts.append(rest[i])
            i += 1
        if not src_parts:
            print(f"{YELLOW}Usage: /skills import <file_or_url> [--local] [--name <name>]{RESET}")
            return None, ""
        try:
            sk = skills_mgr.import_skill(src_parts[0], local=local, custom_name=custom_name)
            print(f"{NV_GREEN}✓ Imported {sk['scope']} skill '{sk['name']}' -> {sk['path']}{RESET}")
        except Exception as e:
            print(f"{RED}Import failed:{RESET} {e}")
        return None, ""

    if sub == "export":
        if not rest:
            print(f"{YELLOW}Usage: /skills export <name> [output_file.md|.json]{RESET}")
            return None, ""
        try:
            out = skills_mgr.export_skill(rest[0], rest[1] if len(rest) > 1 else "")
            print(f"{NV_GREEN}✓ Exported skill '{rest[0]}' -> {out}{RESET}")
        except Exception as e:
            print(f"{RED}Export failed:{RESET} {e}")
        return None, ""

    if sub == "show":
        if not rest:
            print(f"{YELLOW}Usage: /skills show <name>{RESET}")
        else:
            skills_mgr.show_skill(rest[0])
        return None, ""

    if sub in ("remove", "rm", "delete"):
        local: bool | None = None
        cleaned = []
        for p in rest:
            if p in ("--local", "-l"):
                local = True
            elif p in ("--global", "-g"):
                local = False
            else:
                cleaned.append(p)
        if not cleaned:
            print(f"{YELLOW}Usage: /skills remove [--local|--global] <name>{RESET}")
            return None, ""
        if skills_mgr.remove_skill(cleaned[0], local=local):
            print(f"{NV_GREEN}✓ Removed skill '{cleaned[0]}'{RESET}")
        else:
            print(f"{RED}Skill '{cleaned[0]}' not found.{RESET}")
        return None, ""

    if sub == "run":
        if not rest:
            print(f"{YELLOW}Usage: /skills run <name> [prompt]{RESET}")
            return None, ""
        sk = skills_mgr.get(rest[0])
        if not sk:
            print(f"{RED}Skill '{rest[0]}' not found.{RESET} Use /skills to list.")
            return None, ""
        return sk, " ".join(rest[1:]).strip()

    sk = skills_mgr.get(sub)
    if sk:
        return sk, " ".join(rest).strip()

    print(
        f"{YELLOW}Skills commands:{RESET} /skills | /skills make [name] [--local] | /skills import <path|url> [--local] | "
        f"/skills export <name> [out] | /skills show <name> | /skills run <name> [prompt] | /skills remove <name>"
    )
    return None, ""


def expand_at_mentions(
    raw_prompt: str,
    executor: ToolExecutor,
    skills_mgr: SkillManager | None = None,
    images_enabled: bool = True,
) -> tuple[str, list[dict], list[str], dict | None]:
    notes: list[str] = []
    images: list[dict] = []
    attachments: list[str] = []
    matched_skill: dict | None = None
    tokens = raw_prompt.split()
    kept_tokens: list[str] = []

    for tok in tokens:
        low = tok.lower()
        if low in ("@fast", "@smart", "@vision", "@heavy", "@ui"):
            kept_tokens.append(tok)
            continue

        if low.startswith("@skill:") and skills_mgr is not None:
            sk_name = tok[7:].strip()
            sk = skills_mgr.get(sk_name)
            if sk:
                matched_skill = sk
                attachments.append(f'<skill name="{sk["name"]}">\n{sk["instructions"]}\n</skill>')
                notes.append(f"@skill:{sk['name']} ({sk['scope']})")
            else:
                notes.append(f"@skill:{sk_name} not found")
            continue

        if low == "@screen":
            if not images_enabled:
                notes.append("@screen skipped (images are off; use /images on)")
                continue
            ok, summary, _ = executor.execute("screen_capture", {"grid": True})
            if ok and executor.pending_image:
                images.append(executor.pending_image)
                executor.pending_image = None
                notes.append(f"@screen ({summary})")
            else:
                notes.append(f"@screen failed: {summary}")
            continue

        if low == "@git":
            res = subprocess.run(["git", "status", "-sb"], cwd=str(executor.cwd), capture_output=True, text=True)
            diff = subprocess.run(["git", "diff", "--stat"], cwd=str(executor.cwd), capture_output=True, text=True)
            diff_full = subprocess.run(["git", "diff"], cwd=str(executor.cwd), capture_output=True, text=True)
            git_txt = f"=== git status ===\n{res.stdout}\n=== git diff --stat ===\n{diff.stdout}\n=== git diff ===\n{diff_full.stdout[:8000]}"
            attachments.append(git_txt.strip())
            notes.append("@git attached")
            continue

        if low.startswith("@url:"):
            url = tok[5:]
            if url:
                ok, summary, body = executor.execute("web_fetch", {"url": url, "format": "markdown"})
                if ok:
                    attachments.append(f"=== URL: {url} ===\n{body[:10000]}")
                    notes.append(f"@url ({summary})")
                else:
                    notes.append(f"@url failed ({summary})")
            continue

        if tok.startswith("@") and len(tok) > 1:
            candidate = executor._resolve(tok[1:])
            if candidate.is_file():
                try:
                    content = candidate.read_text(encoding="utf-8", errors="replace")[:14000]
                    attachments.append(f'<file path="{tok[1:]}">\n{content}\n</file>')
                    notes.append(f"@{tok[1:]} ({len(content.splitlines())} lines)")
                    continue
                except OSError:
                    pass

        kept_tokens.append(tok)

    text_prompt = " ".join(kept_tokens).strip()
    if attachments:
        text_prompt = (text_prompt + "\n\n" if text_prompt else "") + "\n\n".join(attachments)
    return text_prompt, images, notes, matched_skill


def _strip_all_images(messages: list[dict], note: str = "[image omitted]") -> bool:
    removed = False
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), list):
            parts = [
                p.get("text", "") if p.get("type") == "text" else note
                for p in m["content"]
                if isinstance(p, dict)
            ]
            m["content"] = "\n".join(p for p in parts if p)
            removed = True
    return removed


def _has_active_images(messages: list[dict]) -> bool:
    return any(m.get("role") == "user" and isinstance(m.get("content"), list) for m in messages)


def prune_old_screenshots(messages: list[dict], keep_latest: int = 2) -> None:
    img_indices = [
        i for i, m in enumerate(messages)
        if m.get("role") == "user" and isinstance(m.get("content"), list)
    ]
    for idx in img_indices[:-keep_latest]:
        parts = [
            p.get("text", "") if p.get("type") == "text" else "[earlier screenshot omitted]"
            for p in messages[idx]["content"]
            if isinstance(p, dict)
        ]
        messages[idx]["content"] = "\n".join(p for p in parts if p)


def run_agent_turn(
    api_key: str,
    base_url: str,
    router: SmartRouter,
    router_mode: str,
    manual_model: str,
    effort: str,
    last_tier: str,
    messages: list[dict],
    executor: ToolExecutor,
    mcp: MCPManager,
    skills_mgr: SkillManager,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    stream: bool,
    show_thinking: bool,
    perm_mode: str,
    always_allowed_tools: set[str],
    images_enabled: bool = True,
    enable_tools: bool = True,
) -> tuple[str, str, int, str, int, bool]:
    if DISABLE_IMAGES_RE.search(user_prompt):
        images_enabled = False
        _strip_all_images(messages, "[image omitted per user request]")

    if not images_enabled:
        _strip_all_images(messages, "[image omitted; image mode disabled]")

    if messages and messages[0].get("role") == "system":
        messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())

    turn_start_len = len(messages)
    expanded_prompt, pre_images, at_notes, at_skill = expand_at_mentions(
        user_prompt, executor, skills_mgr=skills_mgr, images_enabled=images_enabled
    )
    for n in at_notes:
        print(f"{DIM}  📎 {n}{RESET}")

    eff_router_mode = router_mode
    eff_effort = effort
    if at_skill:
        if router_mode == "auto" and at_skill.get("tier") not in ("", "auto"):
            eff_router_mode = at_skill["tier"]
        if at_skill.get("effort") in ("low", "medium", "high"):
            eff_effort = at_skill["effort"]

    spinner = Spinner("Routing", hint="")
    spinner.start()
    decision = router.route(
        user_prompt,
        eff_router_mode,
        manual_model,
        effort=eff_effort,
        last_tier=last_tier,
        has_history=len(messages) > 2,
        attached_chars=len(expanded_prompt) - len(user_prompt),
        images_enabled=images_enabled,
    )
    spinner.stop()
    print_route_badge(decision.tier, decision.model, decision.reason, decision.latency_ms)

    active_model = decision.model
    used_tier = decision.tier
    clean_prompt = expanded_prompt
    for prefix in ("@fast ", "@smart ", "@heavy ", "@vision ", "@ui "):
        if clean_prompt.strip().lower().startswith(prefix):
            clean_prompt = clean_prompt.strip()[len(prefix):]
            break

    if pre_images and images_enabled:
        active_model = router.resolve_live_tier("vision")
        used_tier = "vision"
        content_blocks: list[dict] = [{"type": "text", "text": clean_prompt or "Describe what is on my screen."}]
        for img in pre_images:
            content_blocks.append({"type": "image_url", "image_url": {"url": img["url"]}})
        messages.append({"role": "user", "content": content_blocks})
    else:
        messages.append({"role": "user", "content": clean_prompt})

    eff_thinking = False if eff_effort == "low" else show_thinking
    eff_max_tokens = 4096 if eff_effort == "low" else (16384 if eff_effort == "high" else max(max_tokens, 8192))

    all_tools = TOOL_DEFINITIONS + [SUBAGENT_TOOL_DEF] + mcp.get_tool_definitions()
    tools_executed = 0
    turn_tokens = 0
    failed_models: set[str] = set()
    tried_503_vision = 0
    error_retries = 0
    retried_empty = False
    force_direct = False
    step_tools_enabled = enable_tools
    step_spinner = Spinner("Thinking", hint="Shift+Q to stop")
    supports_cancel = "cancel_event" in inspect.signature(chat_completion).parameters

    for _step in range(MAX_TOOL_STEPS):
        prune_old_screenshots(messages, keep_latest=2)
        step_thinking = False if force_direct else eff_thinking
        step_max_tokens = max(eff_max_tokens, 16384) if force_direct else eff_max_tokens
        force_direct = False

        step_spinner.start(f"Thinking · {short_model(active_model)}")
        thinking_started = False
        md = StreamMarkdownPrinter()
        print_lock = threading.Lock()
        cancel_ev = threading.Event()
        result_box: dict = {}
        err_box: list[BaseException] = []
        done_ev = threading.Event()

        def on_think(piece: str) -> None:
            nonlocal thinking_started
            if not step_thinking:
                return
            with print_lock:
                if cancel_ev.is_set():
                    return
                step_spinner.stop()
                if not thinking_started:
                    print(f"{GRAY}╭─ 💭 Thinking (Shift+Q to stop) ───────────────{RESET}")
                    thinking_started = True
                sys.stdout.write(f"{DIM}{piece}{RESET}")
                sys.stdout.flush()

        def on_text(piece: str) -> None:
            nonlocal thinking_started
            with print_lock:
                if cancel_ev.is_set():
                    return
                step_spinner.stop()
                if thinking_started:
                    print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}\n")
                    thinking_started = False
                md.feed(piece)

        def _worker() -> None:
            try:
                call_kwargs = dict(
                    api_key=api_key,
                    base_url=base_url,
                    model=active_model,
                    messages=messages,
                    tools=all_tools if step_tools_enabled else None,
                    temperature=temperature,
                    max_tokens=step_max_tokens,
                    stream=stream,
                    enable_thinking=step_thinking,
                    on_thinking=on_think,
                    on_content=on_text,
                )
                if supports_cancel:
                    call_kwargs["cancel_event"] = cancel_ev
                result_box["res"] = chat_completion(**call_kwargs)
            except BaseException as exc:
                err_box.append(exc)
            finally:
                done_ev.set()

        worker_thread = threading.Thread(target=_worker, daemon=True)
        try:
            with CancelKeyWatcher(cancel_ev):
                worker_thread.start()
                while not done_ev.is_set():
                    if cancel_ev.is_set():
                        break
                    done_ev.wait(timeout=0.05)
        except KeyboardInterrupt:
            cancel_ev.set()
            with print_lock:
                step_spinner.stop()
                if thinking_started:
                    print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}")
                md.finish()
                print(f"\n{YELLOW}[Interrupted]{RESET}\n")
            del messages[turn_start_len:]
            return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled

        if cancel_ev.is_set():
            with print_lock:
                step_spinner.stop()
                if thinking_started:
                    print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}")
                md.finish()
                print(f"\n{YELLOW}◆ Stopped by user (Shift+Q){RESET}\n")
            del messages[turn_start_len:]
            return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled

        if err_box:
            with print_lock:
                step_spinner.stop()
                if thinking_started:
                    print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}")
            err_msg = str(err_box[0])
            low_err = err_msg.lower()
            error_retries += 1

            if error_retries > 4:
                print(f"{RED}Error (max retries reached):{RESET} {err_msg}")
                del messages[turn_start_len:]
                return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled

            if any(code in low_err for code in ("http 503", "http 502", "http 504", "safety screening", "timed out", "timeout")):
                if _has_active_images(messages) and ("503" in low_err or "safety screening" in low_err):
                    failed_models.add(active_model)
                    tried_503_vision += 1
                    if tried_503_vision <= 1:
                        alt = router.resolve_live_tier("vision", exclude=failed_models)
                        if alt not in failed_models:
                            print(f"{YELLOW}NVIDIA image screener returned 503 on {short_model(active_model)}; trying {short_model(alt)}...{RESET}")
                            active_model = alt
                            continue
                    _strip_all_images(
                        messages,
                        "[Image omitted: NVIDIA NIM content safety screening returned HTTP 503. Continue using bash, read_file, http_request, web_fetch(format='html'/'markdown'), system_info, and screen_analyze instead.]",
                    )
                    images_enabled = False
                    if messages and messages[0].get("role") == "system":
                        messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled=False, mcp_summary=mcp.summary_text())
                    print(f"{YELLOW}NVIDIA image screener is down (503) — disabled images and continuing with text/DOM/bash tools...{RESET}")
                    active_model = router.resolve_live_tier("smart", exclude=failed_models - {router.tiers["smart"]})
                    used_tier = "smart"
                    step_tools_enabled = enable_tools
                    continue

                failed_models.add(active_model)
                alt = router.resolve_live_tier("smart", exclude=failed_models)
                if alt not in failed_models:
                    print(f"{YELLOW}{short_model(active_model)} stalled ({err_msg}); failing over to {short_model(alt)}...{RESET}")
                    active_model = alt
                    used_tier = "smart"
                    step_tools_enabled = enable_tools
                    continue

                print(f"{YELLOW}Transient {err_msg}; retrying in 1.2s...{RESET}")
                time.sleep(1.2)
                continue

            if step_tools_enabled and ("tool" in low_err or "function" in low_err):
                if _has_active_images(messages):
                    print(f"{YELLOW}{short_model(active_model)} doesn't support tools with images; retrying image step without tools...{RESET}")
                    step_tools_enabled = False
                    continue
                failed_models.add(active_model)
                alt = router.resolve_live_tier("smart", exclude=failed_models)
                if alt not in failed_models:
                    print(f"{YELLOW}{short_model(active_model)} rejected tools; switching to {short_model(alt)}...{RESET}")
                    active_model = alt
                    continue

            if any(code in low_err for code in ("http 410", "http 404", "end of life", "not found", "does not exist")):
                failed_models.add(active_model)
                fallback_tier = used_tier if used_tier in ("fast", "smart", "heavy", "vision", "ui") else "smart"
                alt = router.resolve_live_tier(fallback_tier, exclude=failed_models)
                if alt not in failed_models:
                    print(f"{YELLOW}{short_model(active_model)} unavailable ({err_msg.split(':')[0]}); falling back to {short_model(alt)}...{RESET}")
                    active_model = alt
                    step_tools_enabled = enable_tools
                    continue

            print(f"{RED}Error:{RESET} {err_msg}")
            del messages[turn_start_len:]
            return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled

        res = result_box["res"]
        step_tools_enabled = enable_tools
        with print_lock:
            step_spinner.stop()
            if thinking_started:
                print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}\n")
            md.finish()

        usage = res.get("usage") or {}
        p_tok = int(usage.get("prompt_tokens", 0))
        c_tok = int(usage.get("completion_tokens", 0))
        t_tok = int(usage.get("total_tokens", 0)) or (p_tok + c_tok)
        if t_tok > 0:
            record_usage(active_model, p_tok, c_tok, t_tok)
            turn_tokens += t_tok

        tool_calls = res.get("tool_calls") or []
        content = res.get("content") or ""
        finish_reason = res.get("finish_reason") or ""

        if not tool_calls and not content.strip():
            if not retried_empty:
                retried_empty = True
                force_direct = True
                print(f"{YELLOW}Model spent budget thinking without answering — retrying directly...{RESET}")
                continue
            print(f"{RED}Model returned an empty response (finish_reason={finish_reason or 'unknown'}). Try /effort high or rephrasing.{RESET}\n")
            del messages[turn_start_len:]
            return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled

        if not tool_calls:
            messages.append({"role": "assistant", "content": content})
            if finish_reason == "length":
                print(f"\n{YELLOW}⚠ Response hit max_tokens ({step_max_tokens}). Type 'continue' or set /effort high for longer replies.{RESET}")
            print(f"{DIM}  ↳ +{fmt_tokens(turn_tokens)} tok{RESET}\n")
            return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled

        messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
        if content:
            print()

        captured_images: list[dict] = []

        for tc in tool_calls:
            fn_name = tc["function"]["name"]
            raw_args = tc["function"].get("arguments") or "{}"
            try:
                fn_args = json.loads(raw_args)
            except json.JSONDecodeError:
                fn_args = {"raw": raw_args}

            print(format_tool_header(fn_name, fn_args))

            if fn_name == "spawn_subagents":
                sub_tasks = fn_args.get("tasks") or []
                needs_rw = any(not bool(t.get("read_only", True)) for t in sub_tasks if isinstance(t, dict))
                approved = (not needs_rw) or (perm_mode == "auto") or ("spawn_subagents" in always_allowed_tools)
                if not approved:
                    choice = ask_permission(f"spawn_subagents with write/bash access ({len(sub_tasks)} tasks)")
                    if choice == "yolo":
                        perm_mode = "auto"
                        approved = True
                        if messages and messages[0].get("role") == "system":
                            messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())
                    elif choice == "always_tool":
                        always_allowed_tools.add("spawn_subagents")
                        approved = True
                    elif choice == "yes":
                        approved = True

                if not approved:
                    # Downgrade to read_only if user denied rw access
                    for t in sub_tasks:
                        if isinstance(t, dict):
                            t["read_only"] = True
                tools_executed += 1
                _ok, _summary, detailed, sub_tok = execute_subagents(
                    tasks=sub_tasks,
                    max_parallel=int(fn_args.get("max_parallel", 4)),
                    api_key=api_key,
                    base_url=base_url,
                    router=router,
                    cwd=executor.cwd,
                )
                turn_tokens += sub_tok
                messages.append({"role": "tool", "tool_call_id": tc["id"], "name": fn_name, "content": detailed})
                continue

            if fn_name == "edit_file" and "path" in fn_args and "old_text" in fn_args and "new_text" in fn_args:
                p = executor._resolve(fn_args["path"])
                if p.is_file():
                    old_raw = p.read_text(encoding="utf-8", errors="replace")
                    if fn_args["old_text"] in old_raw:
                        print_diff_preview(fn_args["path"], old_raw, old_raw.replace(fn_args["old_text"], fn_args["new_text"], 1))
            elif fn_name == "write_file" and "path" in fn_args and "content" in fn_args:
                p = executor._resolve(fn_args["path"])
                old_raw = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
                print_diff_preview(fn_args["path"], old_raw, fn_args["content"])

            is_mcp = fn_name.startswith("mcp__")
            is_ro = mcp.is_read_only(fn_name) if is_mcp else (fn_name in READ_ONLY_TOOLS)

            approved = (
                perm_mode == "auto"
                or (perm_mode == "auto-edits" and fn_name in EDIT_TOOLS)
                or is_ro
                or (fn_name in always_allowed_tools)
            )
            if not approved:
                desc = fn_args.get("command") or fn_args.get("url") or fn_args.get("path") or fn_args.get("keys") or fn_args.get("text") or fn_args.get("target") or fn_name
                choice = ask_permission(f"{fn_name}: {str(desc)[:70]}")
                if choice == "yolo":
                    perm_mode = "auto"
                    approved = True
                    if messages and messages[0].get("role") == "system":
                        messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())
                elif choice == "always_tool":
                    always_allowed_tools.add(fn_name)
                    approved = True
                elif choice == "yes":
                    approved = True

            if not approved:
                print_tool_result(False, "Denied by user")
                messages.append({"role": "tool", "tool_call_id": tc["id"], "name": fn_name, "content": "Permission denied by user."})
                continue

            tools_executed += 1
            if is_mcp:
                ok, summary, detailed = mcp.call_tool(fn_name, fn_args)
                preview = detailed
                pending_img = mcp.pending_image
                mcp.pending_image = None
            else:
                ok, summary, detailed = executor.execute(fn_name, fn_args)
                preview = detailed if fn_name in ("bash", "terminal_session", "web_search", "grep_search", "screen_info", "screen_analyze", "system_info", "http_request", "app_control", "clipboard") else ""
                pending_img = executor.pending_image
                executor.pending_image = None

            print_tool_result(ok, summary, preview)
            if pending_img and not images_enabled:
                pending_img = None
                detailed += "\n[Note: Image attachments are currently disabled due to 503/user preference; do not rely on raw pixels.]"
            messages.append({"role": "tool", "tool_call_id": tc["id"], "name": fn_name, "content": detailed})
            if pending_img:
                captured_images.append(pending_img)

        if captured_images and images_enabled:
            if "vl" not in active_model.lower() and "vision" not in active_model.lower() and active_model not in failed_models:
                cand_v = router.resolve_live_tier("vision", exclude=failed_models)
                if cand_v not in failed_models:
                    active_model = cand_v
                    used_tier = "vision"
                    print(f"{DIM}👁 Switched to vision model -> {short_model(active_model)}{RESET}")
            for img in captured_images:
                w, h = img.get("width", 0), img.get("height", 0)
                dim_note = f" ({w}x{h} px)" if w and h else ""
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"[Captured Screenshot{dim_note}. Inspect visually and use exact pixel coordinates if calling mouse_control.]"},
                            {"type": "image_url", "image_url": {"url": img["url"]}},
                        ],
                    }
                )
        print()

    print(f"{YELLOW}Reached max tool steps ({MAX_TOOL_STEPS}) for this turn.{RESET}")
    return active_model, used_tier, tools_executed, perm_mode, turn_tokens, images_enabled


def export_markdown(path_str: str, messages: list[dict]) -> None:
    if not path_str:
        path_str = f"nvchat_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    out = Path(path_str).expanduser()
    lines = ["# nvchat Session\n"]
    for m in messages:
        role = m.get("role", "")
        if role == "system":
            continue
        content = m.get("content") or ""
        if isinstance(content, list):
            content = "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
        lines.append(f"## {role.capitalize()}\n\n{content}\n")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"{NV_GREEN}Exported conversation to {out}{RESET}")


def compact_history(api_key: str, base_url: str, router: SmartRouter, messages: list[dict]) -> list[dict]:
    if len(messages) <= 5:
        print(f"{DIM}Conversation is already short; nothing to compact.{RESET}")
        return messages
    sys_msg = messages[0]
    tail = messages[-2:]
    middle = messages[1:-2]
    text_dump = "\n".join(f"{m.get('role')}: {str(m.get('content', ''))[:500]}" for m in middle)
    spinner = Spinner("Compacting conversation", hint="")
    spinner.start()
    try:
        fast_m = router.resolve_live_tier("fast")
        res = chat_completion(
            api_key=api_key,
            base_url=base_url,
            model=fast_m,
            messages=[
                {"role": "system", "content": "Summarize the following conversation history concisely, preserving key files, decisions, commands, and facts."},
                {"role": "user", "content": text_dump[:10000]},
            ],
            temperature=0.2,
            max_tokens=600,
            stream=False,
            enable_thinking=False,
        )
        u = res.get("usage") or {}
        record_usage(fast_m, int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0)), int(u.get("total_tokens", 0)))
        summary = res["content"].strip()
        spinner.stop()
        print(f"{NV_GREEN}Compacted {len(middle)} messages into summary.{RESET}")
        return [sys_msg, {"role": "user", "content": f"[Compacted earlier context]\n{summary}"}, *tail]
    except Exception as e:
        spinner.stop()
        print(f"{RED}Compact failed:{RESET} {e}")
        return messages


def main() -> None:
    cfg = load_config()
    tiers = get_tiers(cfg)

    parser = argparse.ArgumentParser(prog="nvchat", description="Open-source NVIDIA NIM Agentic CLI for Linux & macOS")
    parser.add_argument("prompt", nargs="*", help="One-shot prompt (omit for interactive UI)")
    parser.add_argument("-V", "--version", action="version", version=f"nvchat {__version__}")
    parser.add_argument("-m", "--model", default=cfg.get("default_model", tiers["smart"]), help="Manual model ID")
    parser.add_argument("--router", choices=["auto", "fast", "smart", "ui", "vision", "heavy", "manual"], default=cfg.get("router_mode", "auto"))
    parser.add_argument("--effort", choices=["low", "medium", "high"], default=cfg.get("effort", "medium"))
    parser.add_argument("-c", "--continue", dest="cont", action="store_true", help="Resume the most recent saved conversation")
    parser.add_argument("--resume", metavar="ID_OR_NUM", help="Resume a specific saved conversation")
    parser.add_argument("--sessions", action="store_true", help="List saved conversations and exit")
    parser.add_argument("--stats", action="store_true", help="Show token heatmap & peak usage stats")
    parser.add_argument("--mcp", action="store_true", help="List local & global MCP server status and exit")
    parser.add_argument("--skills", action="store_true", help="List local & global saved skills and exit")
    parser.add_argument("--check", action="store_true", help="Check & install missing packages and show backend report")
    parser.add_argument("--listen", action="store_true", help="Listen on mic for 'nvidia' wake word and open fullscreen terminal")
    parser.add_argument("--service", choices=["install", "uninstall", "status", "logs"], help="Manage boot-time voice wake-word service")
    parser.add_argument("--update", action="store_true", help="Update nvchat from GitHub and install missing packages")
    parser.add_argument("--force", action="store_true", help="Force update (stashes local repo edits)")
    parser.add_argument("--yolo", action="store_true", help="Start in auto mode (approve all tools)")
    parser.add_argument("--no-images", action="store_true", help="Disable image/screenshot attachments")
    parser.add_argument("--no-tools", action="store_true", help="Disable agentic tool calling")
    parser.add_argument("--no-think", action="store_true", help="Disable thinking/reasoning traces")
    parser.add_argument("--no-stream", action="store_true", help="Disable SSE streaming")
    parser.add_argument("-t", "--temperature", type=float, default=0.5)
    parser.add_argument("--max-tokens", type=int, default=8192)
    parser.add_argument("--base-url", default=cfg.get("base_url", BASE_URL))
    parser.add_argument("--models", nargs="?", const="", metavar="FILTER", help="List available models")
    parser.add_argument("--set-key", action="store_true", help="Save NVIDIA API key")
    parser.add_argument("--set-model", metavar="MODEL_ID", help="Set default manual model")
    args = parser.parse_args()

    if args.model in tiers:
        args.model = tiers[args.model]

    if args.listen:
        run_voice_listener()
        return

    if args.service:
        if args.service == "install":
            ensure_dependencies(auto_confirm=False, reexec_into_venv=True)
            install_voice_service()
        elif args.service == "uninstall":
            uninstall_voice_service()
        elif args.service == "status":
            print_voice_status()
        elif args.service == "logs":
            print_voice_logs()
        return

    if args.update:
        run_update(force=args.force)
        return

    if args.check:
        ensure_dependencies(auto_confirm=False, reexec_into_venv=True)
        print_doctor_report()
        return

    if args.stats:
        print_stats_dashboard(compute_stats())
        return

    if args.sessions:
        print_sessions_table(list_sessions(), "")
        return

    if args.skills:
        SkillManager(Path.cwd()).print_skills()
        return

    if args.mcp:
        mcp = MCPManager(Path.cwd())
        mcp.reload()
        mcp.print_status()
        mcp.close_all()
        return

    if args.set_key:
        get_api_key(cfg, force_prompt=True)
        if not args.set_model and args.models is None and not args.prompt:
            return

    if args.set_model:
        cfg["default_model"] = args.set_model
        save_config(cfg)
        print(f"{NV_GREEN}Default manual model set to:{RESET} {args.set_model}")
        if args.models is None and not args.prompt:
            return

    if args.models is not None:
        key = get_api_key(cfg, required=False)
        for m in fetch_models(key, args.base_url, args.models):
            print(m)
        return

    ensure_dependencies(auto_confirm=False, reexec_into_venv=True)

    api_key = get_api_key(cfg, required=True)
    cwd = Path.cwd()
    router = SmartRouter(api_key, args.base_url, tiers)
    args.model = router.resolve_model_name(args.model)
    executor = ToolExecutor(cwd)
    skills_mgr = SkillManager(cwd)
    mcp = MCPManager(cwd)
    if mcp.configured_count() > 0:
        sp = Spinner(f"Connecting {mcp.configured_count()} MCP server(s)", hint="")
        sp.start()
        mcp.reload()
        sp.stop()

    piped_text = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
    prompt_text = " ".join(args.prompt).strip()
    full_prompt = f"{prompt_text}\n\n{piped_text}".strip() if (prompt_text and piped_text) else (prompt_text or piped_text)

    router_mode = "manual" if ("-m" in sys.argv or "--model" in sys.argv) and "--router" not in sys.argv else args.router
    effort = args.effort
    show_thinking = not args.no_think
    images_enabled = not args.no_images
    perm_mode = "auto" if args.yolo else cfg.get("perm_mode", "guard")
    if perm_mode not in PERM_MODES:
        perm_mode = "guard"
    always_allowed: set[str] = set()

    session_id = new_session_id()
    messages = [{"role": "system", "content": _build_sys_prompt(cwd, perm_mode, images_enabled, mcp.summary_text())}]
    turns = 0
    total_tools = 0
    session_tokens = 0
    active_model = args.model
    last_tier = ""

    if args.cont or args.resume:
        loaded = load_session(args.resume or "")
        if loaded:
            session_id = loaded["id"]
            messages = loaded.get("messages") or messages
            if not images_enabled:
                _strip_all_images(messages, "[image omitted]")
            if messages and messages[0].get("role") == "system":
                messages[0]["content"] = _build_sys_prompt(cwd, perm_mode, images_enabled, mcp.summary_text())
            turns = loaded.get("turns", 0)
            total_tools = loaded.get("tools_used", 0)
            active_model = loaded.get("model") or active_model
            print(f"{NV_GREEN}Resumed conversation:{RESET} {loaded.get('title', session_id)} ({turns} turns)")
        else:
            print(f"{YELLOW}No matching saved conversation found; starting fresh.{RESET}")

    try:
        if full_prompt:
            used_model, used_tier, used_tools, perm_mode, used_tok, images_enabled = run_agent_turn(
                api_key=api_key,
                base_url=args.base_url,
                router=router,
                router_mode=router_mode,
                manual_model=args.model,
                effort=effort,
                last_tier=last_tier,
                messages=messages,
                executor=executor,
                mcp=mcp,
                skills_mgr=skills_mgr,
                user_prompt=full_prompt,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                stream=not args.no_stream,
                show_thinking=show_thinking,
                perm_mode=perm_mode,
                always_allowed_tools=always_allowed,
                images_enabled=images_enabled,
                enable_tools=not args.no_tools,
            )
            save_session(session_id, messages, used_model, executor.cwd, turns + 1, total_tools + used_tools)
            return

        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        composer = PromptComposer(HISTORY_FILE)
        print_banner(
            router_mode,
            tiers,
            active_model,
            cwd,
            perm_mode,
            effort,
            session_id,
            compute_stats(),
            mcp_summary=mcp.summary_text(),
            skills_count=len(skills_mgr.list_skills()),
        )

        while True:
            cur_stats = compute_stats()
            ui_state = {
                "router_mode": router_mode,
                "active_model": active_model,
                "effort": effort,
                "perm_mode": perm_mode,
                "session_tokens": session_tokens,
                "today_tokens": cur_stats["today_tokens"],
            }

            def cycle_mode() -> None:
                nonlocal perm_mode
                perm_mode = PERM_MODES[(PERM_MODES.index(perm_mode) + 1) % len(PERM_MODES)]
                ui_state["perm_mode"] = perm_mode
                if messages and messages[0].get("role") == "system":
                    messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())

            try:
                user_text = composer.read(executor.cwd, ui_state, cycle_mode).strip()
            except EOFError:
                print("\nBye!")
                break
            except KeyboardInterrupt:
                print()
                continue

            if not user_text:
                continue

            turn_router_mode = router_mode
            turn_effort = effort

            if user_text.startswith("/"):
                parts = user_text.split(maxsplit=1)
                cmd = parts[0].lower()
                arg = parts[1].strip() if len(parts) > 1 else ""

                if cmd in ("/exit", "/quit", "/q"):
                    break
                elif cmd == "/help":
                    print_help()
                    continue
                elif cmd == "/mcp":
                    handle_mcp_command(arg, mcp)
                    continue
                elif cmd == "/skills":
                    sk_run, sk_extra = handle_skills_command(arg, skills_mgr)
                    if not sk_run:
                        continue
                    user_text = f"@skill:{sk_run['name']} {sk_extra}".strip()
                elif cmd == "/skill":
                    sp_parts = arg.split(maxsplit=1)
                    if not sp_parts:
                        skills_mgr.print_skills()
                        continue
                    sk = skills_mgr.get(sp_parts[0])
                    if not sk:
                        print(f"{RED}Skill '{sp_parts[0]}' not found.{RESET} Use /skills to list.")
                        continue
                    extra = sp_parts[1].strip() if len(sp_parts) > 1 else "Apply this skill to the current directory/task."
                    user_text = f"@skill:{sk['name']} {extra}".strip()
                elif cmd in ("/ui", "/design"):
                    goal = arg or "Inspect the UI files in this directory, fix any CSS/layout/contrast/responsiveness issues, and upgrade visual polish."
                    user_text = UI_IMPROVE_TEMPLATE.format(goal=goal)
                    turn_router_mode = "ui"
                    turn_effort = "high"
                elif cmd == "/images":
                    if arg.lower() in ("on", "true", "1"):
                        images_enabled = True
                        print(f"{NV_GREEN}Image/screenshot mode:{RESET} ON")
                    elif arg.lower() in ("off", "false", "0"):
                        images_enabled = False
                        _strip_all_images(messages, "[image omitted]")
                        print(f"{YELLOW}Image/screenshot mode:{RESET} OFF (stripped cached images)")
                    else:
                        print(f"Image/screenshot mode: {BOLD}{'ON' if images_enabled else 'OFF'}{RESET} (usage: /images on|off)")
                    continue
                elif cmd == "/voice":
                    sub = arg.lower()
                    if sub == "install":
                        install_voice_service()
                    elif sub == "uninstall":
                        uninstall_voice_service()
                    elif sub == "logs":
                        print_voice_logs()
                    elif sub == "test":
                        print(f"{NV_MINT}Testing foreground mic wake-word listener (Ctrl+C to stop)...{RESET}")
                        run_voice_listener()
                    else:
                        print_voice_status()
                    continue
                elif cmd == "/doctor":
                    ensure_dependencies(auto_confirm=False, reexec_into_venv=False)
                    print_doctor_report()
                    continue
                elif cmd == "/update":
                    updated, _ = run_update(force=("--force" in arg or "-f" in arg))
                    if updated:
                        mcp.close_all()
                        if turns > 0:
                            save_session(session_id, messages, active_model, executor.cwd, turns, total_tools)
                            restart_args = [sys.executable, str(REPO_DIR / "nvchat"), "--resume", session_id]
                        else:
                            restart_args = [sys.executable, str(REPO_DIR / "nvchat")]
                        if perm_mode == "auto":
                            restart_args.append("--yolo")
                        print(f"{NV_GREEN}Reloading nvchat...{RESET}\n")
                        os.execv(sys.executable, restart_args)
                    continue
                elif cmd in ("/stats", "/heatmap", "/usage", "/tokens"):
                    print()
                    print_stats_dashboard(compute_stats())
                    continue
                elif cmd == "/status":
                    draw_box(
                        [
                            f"{NV_GREEN}{BOLD}nvchat Status{RESET}",
                            f"  {GRAY}Router Mode  {RESET}{NV_LIME}{router_mode}{RESET}  (effort: {effort})",
                            f"  {GRAY}Active Model {RESET}{NV_GREEN}{active_model}{RESET}",
                            f"  {GRAY}Perm Mode    {RESET}{perm_mode}  {GRAY}Images:{RESET} {'ON' if images_enabled else 'OFF'}",
                            f"  {GRAY}MCP / Skills {RESET}{mcp.summary_text() or 'none'} · {len(skills_mgr.list_skills())} skills",
                            f"  {GRAY}Directory    {RESET}{short_cwd(executor.cwd)}",
                            f"  {GRAY}Session      {RESET}{session_id} · {turns} turns · {fmt_tokens(session_tokens)} tok",
                        ],
                        border_color=NV_EMERALD,
                    )
                    print()
                    continue
                elif cmd == "/effort":
                    if arg in ("low", "medium", "high"):
                        effort = arg
                        print(f"{NV_GREEN}Effort set to:{RESET} {effort}")
                    else:
                        print(f"Current effort: {NV_LIME}{effort}{RESET} (options: low | medium | high)")
                    continue
                elif cmd == "/diff":
                    res = subprocess.run(["git", "status", "-sb"], cwd=str(executor.cwd), capture_output=True, text=True)
                    diff = subprocess.run(["git", "diff", "--stat"], cwd=str(executor.cwd), capture_output=True, text=True)
                    print(res.stdout.strip() or "(not a git repo)")
                    if diff.stdout.strip():
                        print(diff.stdout.strip())
                    print()
                    continue
                elif cmd == "/compact":
                    messages = compact_history(api_key, args.base_url, router, messages)
                    continue
                elif cmd in ("/sessions", "/convos", "/history"):
                    print_sessions_table(list_sessions(), session_id)
                    continue
                elif cmd == "/resume":
                    loaded = load_session(arg)
                    if not loaded:
                        print(f"{RED}Conversation not found.{RESET} Use /sessions to list saved IDs.")
                    else:
                        session_id = loaded["id"]
                        messages = loaded.get("messages") or messages
                        if not images_enabled:
                            _strip_all_images(messages, "[image omitted]")
                        if messages and messages[0].get("role") == "system":
                            messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())
                        turns = loaded.get("turns", 0)
                        total_tools = loaded.get("tools_used", 0)
                        active_model = loaded.get("model") or active_model
                        print(f"{NV_GREEN}Resumed:{RESET} {loaded.get('title', session_id)} ({turns} turns)")
                    continue
                elif cmd == "/delete":
                    if not arg:
                        print(f"{YELLOW}Usage: /delete <num or id>{RESET}")
                    else:
                        deleted = delete_session(arg)
                        print(f"{NV_GREEN}Deleted session {deleted}{RESET}" if deleted else f"{RED}Session not found.{RESET}")
                    continue
                elif cmd == "/save":
                    export_markdown(arg, messages)
                    continue
                elif cmd == "/router":
                    if arg == "refresh":
                        router.get_live_models(refresh=True)
                        print(f"{NV_GREEN}Refreshed live NVIDIA NIM model catalog.{RESET}")
                    elif arg in ("auto", "fast", "smart", "ui", "vision", "heavy", "manual"):
                        router_mode = arg
                        print(f"{NV_GREEN}Router mode:{RESET} {router_mode}")
                    else:
                        print(f"Router mode: {NV_LIME}{router_mode}{RESET} | Tiers: {tiers}")
                    continue
                elif cmd == "/models":
                    try:
                        models = fetch_models(api_key, args.base_url, arg)
                        for m in models:
                            print(f"  {m}")
                        print(f"{DIM}({len(models)} models){RESET}")
                    except RuntimeError as e:
                        print(f"{RED}{e}{RESET}")
                    continue
                elif cmd == "/model":
                    if not arg:
                        print(f"Active model: {NV_GREEN}{active_model}{RESET}")
                    else:
                        resolved = router.resolve_model_name(arg)
                        args.model = resolved
                        active_model = resolved
                        router_mode = "manual"
                        print(f"{NV_GREEN}Switched to manual model:{RESET} {resolved}")
                    continue
                elif cmd == "/yolo":
                    perm_mode = "guard" if perm_mode == "auto" else "auto"
                    if messages and messages[0].get("role") == "system":
                        messages[0]["content"] = _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())
                    print(f"Auto mode: {BOLD}{'ON' if perm_mode == 'auto' else 'OFF'}{RESET}")
                    continue
                elif cmd == "/think":
                    show_thinking = not show_thinking
                    print(f"Thinking traces: {BOLD}{'ON' if show_thinking else 'OFF'}{RESET}")
                    continue
                elif cmd == "/cd":
                    if arg:
                        target = executor._resolve(arg)
                        if target.is_dir():
                            executor.cwd = target
                            skills_mgr.cwd = target
                            mcp.reload(target)
                            messages[0]["content"] = _build_sys_prompt(target, perm_mode, images_enabled, mcp.summary_text())
                            print(f"{NV_GREEN}Changed directory to:{RESET} {target}")
                            if mcp.servers:
                                print(f"{DIM}MCP reloaded: {mcp.summary_text()}{RESET}")
                        else:
                            print(f"{RED}Not a directory:{RESET} {target}")
                    continue
                elif cmd == "/clear":
                    session_id = new_session_id()
                    messages = [{"role": "system", "content": _build_sys_prompt(executor.cwd, perm_mode, images_enabled, mcp.summary_text())}]
                    turns = 0
                    total_tools = 0
                    session_tokens = 0
                    last_tier = ""
                    print(f"{YELLOW}Started fresh conversation ({session_id}).{RESET}")
                    continue
                else:
                    print(f"{YELLOW}Unknown command: {cmd}. Type /help.{RESET}")
                    continue

            print()
            used_model, used_tier, used_tools, perm_mode, turn_tok, images_enabled = run_agent_turn(
                api_key=api_key,
                base_url=args.base_url,
                router=router,
                router_mode=turn_router_mode,
                manual_model=args.model,
                effort=turn_effort,
                last_tier=last_tier,
                messages=messages,
                executor=executor,
                mcp=mcp,
                skills_mgr=skills_mgr,
                user_prompt=user_text,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                stream=not args.no_stream,
                show_thinking=show_thinking,
                perm_mode=perm_mode,
                always_allowed_tools=always_allowed,
                images_enabled=images_enabled,
                enable_tools=not args.no_tools,
            )
            active_model = used_model
            last_tier = used_tier
            total_tools += used_tools
            session_tokens += turn_tok
            turns += 1
            save_session(session_id, messages, active_model, executor.cwd, turns, total_tools)
    finally:
        mcp.close_all()
        if turns > 0:
            save_session(session_id, messages, active_model, executor.cwd, turns, total_tools)
