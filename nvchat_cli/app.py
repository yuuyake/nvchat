cat << 'EOF' > ~/nvchat/nvchat_cli/app.py
import argparse
import json
import readline
import sys
from datetime import datetime
from pathlib import Path

from .client import chat_completion, fetch_models
from .config import BASE_URL, CONFIG_DIR, HISTORY_FILE, get_api_key, get_tiers, load_config, save_config
from .router import SmartRouter
from .storage import delete_session, list_sessions, load_session, new_session_id, save_session
from .tools import READ_ONLY_TOOLS, TOOL_DEFINITIONS, ToolExecutor
from .ui import (
    BOLD,
    CYAN,
    DIM,
    GRAY,
    GREEN,
    ORANGE,
    RED,
    RESET,
    YELLOW,
    Spinner,
    StreamMarkdownPrinter,
    ask_permission,
    format_tool_header,
    print_banner,
    print_diff_preview,
    print_route_badge,
    print_sessions_table,
    print_status_rule,
    print_tool_result,
    rl_wrap,
    short_model,
)

AGENT_SYSTEM_PROMPT = """You are nvchat, an agentic desktop & coding AI running on the user's Linux Mint machine.
You have tools to:
- See the user's desktop (`screen_capture`, `screen_info`)
- Control the mouse cursor (`mouse_control`) and keyboard (`keyboard_control`)
- Run bash commands (`bash`), open new Mint desktop terminals (`open_terminal`), and manage background sessions (`terminal_session`)
- Open URLs (`browser_open`), search the web (`web_search`), and fetch pages (`web_fetch`)
- Read/write/edit/search workspace files (`read_file`, `write_file`, `edit_file`, `list_files`, `grep_search`)

Desktop GUI workflow rules:
- ALWAYS call `screen_capture` (and optionally `screen_info`) BEFORE clicking or typing into GUI windows so you can see the exact layout and pixel coordinates.
- After performing mouse clicks or typing in a GUI app, take another `screen_capture` to verify the result when needed.
- Be concise, accurate, and careful with desktop actions.
- Current working directory: {cwd}"""


def print_help() -> None:
    print(
        f"""
{BOLD}Commands:{RESET}
  {CYAN}/help{RESET}                                  Show this help
  {CYAN}/sessions{RESET}                              List auto-saved conversations
  {CYAN}/resume [num|id]{RESET}                       Resume last (or chosen) conversation
  {CYAN}/delete <num|id>{RESET}                       Delete a saved conversation
  {CYAN}/save [file.md]{RESET}                        Export conversation to Markdown
  {CYAN}/router [auto|fast|smart|vision|heavy|manual]{RESET}  Set routing mode
  {CYAN}/models [filter]{RESET}                       List live build.nvidia.com models
  {CYAN}/model <id>{RESET}                            Switch manual model
  {CYAN}/yolo{RESET}                                  Toggle auto-approve for all tools
  {CYAN}/think{RESET}                                 Toggle reasoning traces
  {CYAN}/cd <path>{RESET}                             Change working directory
  {CYAN}/clear{RESET}                                 Start a fresh conversation
  {CYAN}/exit{RESET} or {CYAN}Ctrl+D{RESET}                        Quit

{BOLD}Quick Routing Prefixes:{RESET}
  {CYAN}@fast <prompt>{RESET}     Quick chat ({DIM}lightning-30b{RESET})
  {CYAN}@smart <prompt>{RESET}    Coding & tools ({DIM}super-vl-120b{RESET})
  {CYAN}@vision <prompt>{RESET}   Desktop vision & GUI control ({DIM}super-vl-120b{RESET})
  {CYAN}@heavy <prompt>{RESET}    Large refactors ({DIM}qwen3-coder-480b{RESET})

{DIM}Multi-line input: enter \"\"\" on a line, paste/type, then \"\"\" to send.{RESET}
"""
    )


def read_user_input(prompt_str: str) -> str:
    line = input(prompt_str)
    if line.strip() == '"""':
        print(f'{DIM}(Multi-line mode: end with """ on its own line){RESET}')
        buf = []
        while True:
            sub = input(f"{rl_wrap(GRAY)}... {rl_wrap(RESET)}")
            if sub.strip() == '"""':
                break
            buf.append(sub)
        return "\n".join(buf)
    return line


def prune_old_screenshots(messages: list[dict], keep_latest: int = 2) -> None:
    """Keep only the newest N base64 images in memory so context stays fast."""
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
    messages: list[dict],
    executor: ToolExecutor,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    stream: bool,
    show_thinking: bool,
    yolo: bool,
    always_allowed_tools: set[str],
    enable_tools: bool = True,
) -> tuple[str, int, bool]:
    spinner = Spinner("Routing")
    spinner.start()
    decision = router.route(user_prompt, router_mode, manual_model, has_history=len(messages) > 2)
    spinner.stop()
    print_route_badge(decision.tier, decision.model, decision.reason, decision.latency_ms)

    active_model = decision.model
    clean_prompt = user_prompt
    for prefix in ("@fast ", "@smart ", "@heavy ", "@vision "):
        if clean_prompt.strip().lower().startswith(prefix):
            clean_prompt = clean_prompt.strip()[len(prefix):]
            break

    messages.append({"role": "user", "content": clean_prompt})
    tools_executed = 0

    for _step in range(20):
        prune_old_screenshots(messages, keep_latest=2)
        spinner.start(f"Thinking · {short_model(active_model)}")
        thinking_started = False
        md = StreamMarkdownPrinter()

        def on_think(piece: str) -> None:
            nonlocal thinking_started
            if not show_thinking:
                return
            spinner.stop()
            if not thinking_started:
                print(f"{GRAY}╭─ 💭 Thinking ─────────────────────────────────{RESET}")
                thinking_started = True
            sys.stdout.write(f"{DIM}{piece}{RESET}")
            sys.stdout.flush()

        def on_text(piece: str) -> None:
            nonlocal thinking_started
            spinner.stop()
            if thinking_started:
                print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}\n")
                thinking_started = False
            md.feed(piece)

        try:
            res = chat_completion(
                api_key=api_key,
                base_url=base_url,
                model=active_model,
                messages=messages,
                tools=TOOL_DEFINITIONS if enable_tools else None,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
                enable_thinking=show_thinking,
                on_thinking=on_think,
                on_content=on_text,
            )
        except RuntimeError as e:
            spinner.stop()
            if thinking_started:
                print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}")
            err_msg = str(e)
            if enable_tools and ("tool" in err_msg.lower() or "404" in err_msg or "image" in err_msg.lower()) and active_model != router.tiers["vision"]:
                print(f"{YELLOW}Switching to {short_model(router.tiers['vision'])} for compatibility...{RESET}")
                active_model = router.tiers["vision"]
                continue
            print(f"{RED}Error:{RESET} {err_msg}")
            messages.pop()
            return active_model, tools_executed, yolo
        except KeyboardInterrupt:
            spinner.stop()
            print(f"\n{YELLOW}[Interrupted]{RESET}")
            md.finish()
            return active_model, tools_executed, yolo

        spinner.stop()
        if thinking_started:
            print(f"\n{GRAY}╰───────────────────────────────────────────────{RESET}\n")
        md.finish()

        tool_calls = res.get("tool_calls") or []
        content = res.get("content") or ""

        if not tool_calls:
            if content:
                messages.append({"role": "assistant", "content": content})
                print()
            return active_model, tools_executed, yolo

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

            approved = yolo or (fn_name in READ_ONLY_TOOLS) or (fn_name in always_allowed_tools)
            if not approved:
                desc = fn_args.get("command") or fn_args.get("url") or fn_args.get("path") or fn_args.get("keys") or fn_args.get("text") or fn_name
                choice = ask_permission(f"{fn_name}: {str(desc)[:70]}")
                if choice == "yolo":
                    yolo = True
                    approved = True
                elif choice == "always_tool":
                    always_allowed_tools.add(fn_name)
                    approved = True
                elif choice == "yes":
                    approved = True

            if not approved:
                print_tool_result(False, "Denied by user")
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": fn_name,
                        "content": "Permission denied by user.",
                    }
                )
                continue

            tools_executed += 1
            ok, summary, detailed = executor.execute(fn_name, fn_args)
            preview = detailed if fn_name in ("bash", "terminal_session", "web_search", "grep_search", "screen_info") else ""
            print_tool_result(ok, summary, preview)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": fn_name,
                    "content": detailed,
                }
            )
            if executor.pending_image:
                captured_images.append(executor.pending_image)
                executor.pending_image = None

        if captured_images:
            # Ensure active model supports image inputs
            if active_model != router.tiers["vision"] and "vl" not in active_model.lower() and "vision" not in active_model.lower():
                active_model = router.tiers["vision"]
                print(f"{DIM}👁 Switched to vision model → {short_model(active_model)}{RESET}")
            for img in captured_images:
                w, h = img.get("width", 0), img.get("height", 0)
                dim_note = f" ({w}x{h} px)" if w and h else ""
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": f"[Live Desktop Screenshot{dim_note}. Inspect the UI and use exact pixel coordinates if calling mouse_control.]",
                            },
                            {"type": "image_url", "image_url": {"url": img["url"]}},
                        ],
                    }
                )
        print()

    print(f"{YELLOW}Reached max tool steps (20) for this turn.{RESET}")
    return active_model, tools_executed, yolo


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
    print(f"{GREEN}Exported conversation to {out}{RESET}")


def main() -> None:
    cfg = load_config()
    tiers = get_tiers(cfg)

    parser = argparse.ArgumentParser(prog="nvchat", description="Claude Code-style Desktop & Coding CLI for build.nvidia.com")
    parser.add_argument("prompt", nargs="*", help="One-shot prompt (omit for interactive UI)")
    parser.add_argument("-m", "--model", default=cfg.get("default_model", tiers["smart"]), help="Manual model ID")
    parser.add_argument("--router", choices=["auto", "fast", "smart", "vision", "heavy", "manual"], default=cfg.get("router_mode", "auto"))
    parser.add_argument("-c", "--continue", dest="cont", action="store_true", help="Resume the most recent saved conversation")
    parser.add_argument("--resume", metavar="ID_OR_NUM", help="Resume a specific saved conversation")
    parser.add_argument("--sessions", action="store_true", help="List saved conversations and exit")
    parser.add_argument("--yolo", action="store_true", help="Auto-approve all tool calls")
    parser.add_argument("--no-tools", action="store_true", help="Disable agentic tool calling")
    parser.add_argument("--no-think", action="store_true", help="Disable thinking/reasoning traces")
    parser.add_argument("--no-stream", action="store_true", help="Disable SSE streaming")
    parser.add_argument("-t", "--temperature", type=float, default=0.5)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--base-url", default=cfg.get("base_url", BASE_URL))
    parser.add_argument("--models", nargs="?", const="", metavar="FILTER", help="List available models")
    parser.add_argument("--set-key", action="store_true", help="Save NVIDIA API key")
    parser.add_argument("--set-model", metavar="MODEL_ID", help="Set default manual model")
    args = parser.parse_args()

    if args.sessions:
        print_sessions_table(list_sessions(), "")
        return

    if args.set_key:
        get_api_key(cfg, force_prompt=True)
        if not args.set_model and args.models is None and not args.prompt:
            return

    if args.set_model:
        cfg["default_model"] = args.set_model
        save_config(cfg)
        print(f"{GREEN}Default manual model set to:{RESET} {args.set_model}")
        if args.models is None and not args.prompt:
            return

    if args.models is not None:
        key = get_api_key(cfg, required=False)
        for m in fetch_models(key, args.base_url, args.models):
            print(m)
        return

    api_key = get_api_key(cfg, required=True)
    cwd = Path.cwd()
    router = SmartRouter(api_key, args.base_url, tiers)
    executor = ToolExecutor(cwd)

    piped_text = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
    prompt_text = " ".join(args.prompt).strip()
    full_prompt = f"{prompt_text}\n\n{piped_text}".strip() if (prompt_text and piped_text) else (prompt_text or piped_text)

    router_mode = "manual" if ("-m" in sys.argv or "--model" in sys.argv) and "--router" not in sys.argv else args.router
    show_thinking = not args.no_think
    yolo = args.yolo
    always_allowed: set[str] = set()

    session_id = new_session_id()
    messages = [{"role": "system", "content": AGENT_SYSTEM_PROMPT.format(cwd=str(cwd))}]
    turns = 0
    total_tools = 0
    active_model = args.model

    if args.cont or args.resume:
        loaded = load_session(args.resume or "")
        if loaded:
            session_id = loaded["id"]
            messages = loaded.get("messages") or messages
            turns = loaded.get("turns", 0)
            total_tools = loaded.get("tools_used", 0)
            active_model = loaded.get("model") or active_model
            print(f"{GREEN}Resumed conversation:{RESET} {loaded.get('title', session_id)} ({turns} turns)")
        else:
            print(f"{YELLOW}No matching saved conversation found; starting fresh.{RESET}")

    if full_prompt:
        used_model, used_tools, yolo = run_agent_turn(
            api_key=api_key,
            base_url=args.base_url,
            router=router,
            router_mode=router_mode,
            manual_model=args.model,
            messages=messages,
            executor=executor,
            user_prompt=full_prompt,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            stream=not args.no_stream,
            show_thinking=show_thinking,
            yolo=yolo,
            always_allowed_tools=always_allowed,
            enable_tools=not args.no_tools,
        )
        save_session(session_id, messages, used_model, executor.cwd, turns + 1, total_tools + used_tools)
        return

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if HISTORY_FILE.exists():
        try:
            readline.read_history_file(str(HISTORY_FILE))
        except OSError:
            pass
    readline.set_history_length(1000)

    print_banner(router_mode, tiers, active_model, cwd, yolo, session_id)

    try:
        while True:
            print_status_rule(router_mode, active_model, executor.cwd, total_tools, turns)
            prompt_str = f"{rl_wrap(ORANGE)}{rl_wrap(BOLD)}❯{rl_wrap(RESET)} "
            try:
                user_text = read_user_input(prompt_str).strip()
            except EOFError:
                print("\nBye!")
                break
            except KeyboardInterrupt:
                print()
                continue

            if not user_text:
                continue

            if user_text.startswith("/"):
                parts = user_text.split(maxsplit=1)
                cmd = parts[0].lower()
                arg = parts[1].strip() if len(parts) > 1 else ""

                if cmd in ("/exit", "/quit", "/q"):
                    break
                elif cmd == "/help":
                    print_help()
                elif cmd in ("/sessions", "/convos", "/history"):
                    print_sessions_table(list_sessions(), session_id)
                elif cmd == "/resume":
                    loaded = load_session(arg)
                    if not loaded:
                        print(f"{RED}Conversation not found.{RESET} Use /sessions to list saved IDs.")
                    else:
                        session_id = loaded["id"]
                        messages = loaded.get("messages") or messages
                        turns = loaded.get("turns", 0)
                        total_tools = loaded.get("tools_used", 0)
                        active_model = loaded.get("model") or active_model
                        print(f"{GREEN}Resumed:{RESET} {loaded.get('title', session_id)} ({turns} turns)")
                elif cmd == "/delete":
                    if not arg:
                        print(f"{YELLOW}Usage: /delete <num or id>{RESET}")
                    else:
                        deleted = delete_session(arg)
                        print(f"{GREEN}Deleted session {deleted}{RESET}" if deleted else f"{RED}Session not found.{RESET}")
                elif cmd == "/save":
                    export_markdown(arg, messages)
                elif cmd == "/router":
                    if arg in ("auto", "fast", "smart", "vision", "heavy", "manual"):
                        router_mode = arg
                        print(f"{GREEN}Router mode:{RESET} {router_mode}")
                    else:
                        print(f"Router mode: {CYAN}{router_mode}{RESET} | Tiers: {tiers}")
                elif cmd == "/models":
                    try:
                        models = fetch_models(api_key, args.base_url, arg)
                        for m in models:
                            print(f"  {m}")
                        print(f"{DIM}({len(models)} models){RESET}")
                    except RuntimeError as e:
                        print(f"{RED}{e}{RESET}")
                elif cmd == "/model":
                    if not arg:
                        print(f"Active model: {GREEN}{active_model}{RESET}")
                    else:
                        args.model = arg
                        active_model = arg
                        router_mode = "manual"
                        print(f"{GREEN}Switched to manual model:{RESET} {arg}")
                elif cmd == "/yolo":
                    yolo = not yolo
                    print(f"YOLO auto-approve: {BOLD}{'ON' if yolo else 'OFF'}{RESET}")
                elif cmd == "/think":
                    show_thinking = not show_thinking
                    print(f"Thinking traces: {BOLD}{'ON' if show_thinking else 'OFF'}{RESET}")
                elif cmd == "/cd":
                    if arg:
                        target = executor._resolve(arg)
                        if target.is_dir():
                            executor.cwd = target
                            messages[0]["content"] = AGENT_SYSTEM_PROMPT.format(cwd=str(target))
                            print(f"{GREEN}Changed directory to:{RESET} {target}")
                        else:
                            print(f"{RED}Not a directory:{RESET} {target}")
                elif cmd == "/clear":
                    session_id = new_session_id()
                    messages = [{"role": "system", "content": AGENT_SYSTEM_PROMPT.format(cwd=str(executor.cwd))}]
                    turns = 0
                    total_tools = 0
                    print(f"{YELLOW}Started fresh conversation ({session_id}).{RESET}")
                else:
                    print(f"{YELLOW}Unknown command: {cmd}. Type /help.{RESET}")
                continue

            print()
            used_model, used_tools, yolo = run_agent_turn(
                api_key=api_key,
                base_url=args.base_url,
                router=router,
                router_mode=router_mode,
                manual_model=args.model,
                messages=messages,
                executor=executor,
                user_prompt=user_text,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                stream=not args.no_stream,
                show_thinking=show_thinking,
                yolo=yolo,
                always_allowed_tools=always_allowed,
                enable_tools=not args.no_tools,
            )
            active_model = used_model
            total_tools += used_tools
            turns += 1
            save_session(session_id, messages, active_model, executor.cwd, turns, total_tools)
    finally:
        if turns > 0:
            save_session(session_id, messages, active_model, executor.cwd, turns, total_tools)
        try:
            readline.write_history_file(str(HISTORY_FILE))
        except OSError:
            pass
EOF
