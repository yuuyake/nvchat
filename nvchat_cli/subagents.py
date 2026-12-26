import concurrent.futures
import json
import threading
import time
from pathlib import Path

from .client import chat_completion
from .router import SmartRouter
from .tools import READ_ONLY_TOOLS, TOOL_DEFINITIONS, ToolExecutor
from .ui import CYAN, DIM, GRAY, NV_GREEN, NV_LIME, NV_MINT, RED, RESET, YELLOW, CancelKeyWatcher, Spinner, short_model
from .usage import fmt_tokens, record_usage

SUBAGENT_TOOL_DEF = {
    "type": "function",
    "function": {
        "name": "spawn_subagents",
        "description": (
            "Summon 1 to 6 specialized subagents running in parallel on build.nvidia.com models "
            "to complete subtasks faster (e.g. searching the web, reading/analyzing different files or modules, "
            "checking system state, or drafting components concurrently) and return all results."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "List of independent subtasks to run concurrently (max 6).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Short role label (e.g. 'researcher', 'css-auditor', 'backend-scan')."},
                            "task": {"type": "string", "description": "Detailed, self-contained task instructions for this subagent."},
                            "tier": {
                                "type": "string",
                                "description": "Model tier ('fast', 'smart', 'ui', 'heavy', 'vision') or exact build.nvidia.com model ID (default 'fast').",
                            },
                            "read_only": {
                                "type": "boolean",
                                "description": "Restrict subagent to read-only inspection/web tools (default true). Set false only if it must run bash or edit files.",
                            },
                        },
                        "required": ["name", "task"],
                    },
                },
                "max_parallel": {
                    "type": "integer",
                    "description": "Max concurrent subagents (default 4, max 6).",
                },
            },
            "required": ["tasks"],
        },
    },
}

SUBAGENT_SYSTEM_PROMPT = """You are a focused subagent ('{name}') spawned by nvchat to complete ONE specific subtask quickly and accurately.
Current working directory: {cwd}
Rules:
- Execute the needed tools immediately; do not ask follow-up questions.
- Return a concise, factual report with exact file paths, line numbers, findings, or outputs so the main agent can synthesize everything."""


def _subagent_tools(read_only: bool) -> list[dict]:
    allowed = READ_ONLY_TOOLS if read_only else {
        t["function"]["name"] for t in TOOL_DEFINITIONS
    }
    return [
        t for t in TOOL_DEFINITIONS
        if t["function"]["name"] in allowed and t["function"]["name"] != "spawn_subagents"
    ]


def _resolve_subagent_model(router: SmartRouter, tier_or_model: str) -> str:
    val = (tier_or_model or "fast").strip()
    low = val.lower()
    if low in ("fast", "smart", "ui", "heavy", "vision"):
        return router.resolve_live_tier(low)
    return router.resolve_model_name(val)


def _run_single_subagent(
    idx: int,
    spec: dict,
    api_key: str,
    base_url: str,
    router: SmartRouter,
    cwd: Path,
    cancel_event: threading.Event,
) -> dict:
    name = str(spec.get("name") or f"agent-{idx + 1}")[:32]
    task_text = str(spec.get("task") or "").strip()
    read_only = bool(spec.get("read_only", True))
    tier_arg = str(spec.get("tier") or "fast")
    model = _resolve_subagent_model(router, tier_arg)

    executor = ToolExecutor(cwd)
    tools = _subagent_tools(read_only)
    messages = [
        {"role": "system", "content": SUBAGENT_SYSTEM_PROMPT.format(name=name, cwd=str(cwd))},
        {"role": "user", "content": task_text},
    ]

    t0 = time.monotonic()
    total_prompt_tok = 0
    total_comp_tok = 0
    tools_used = 0
    failed_models: set[str] = set()

    for _step in range(10):
        if cancel_event.is_set():
            return {
                "name": name,
                "model": model,
                "ok": False,
                "elapsed": time.monotonic() - t0,
                "tools": tools_used,
                "prompt_tokens": total_prompt_tok,
                "completion_tokens": total_comp_tok,
                "output": "Cancelled by user (Shift+Q).",
            }

        try:
            res = chat_completion(
                api_key=api_key,
                base_url=base_url,
                model=model,
                messages=messages,
                tools=tools,
                temperature=0.3,
                max_tokens=4096,
                stream=False,
                enable_thinking=False,
                timeout=60,
                cancel_event=cancel_event,
            )
        except RuntimeError as e:
            err = str(e).lower()
            failed_models.add(model)
            if any(k in err for k in ("410", "404", "504", "timed out", "timeout", "tool")):
                alt = router.resolve_live_tier("fast", exclude=failed_models)
                if alt not in failed_models:
                    model = alt
                    continue
            return {
                "name": name,
                "model": model,
                "ok": False,
                "elapsed": time.monotonic() - t0,
                "tools": tools_used,
                "prompt_tokens": total_prompt_tok,
                "completion_tokens": total_comp_tok,
                "output": f"Error: {e}",
            }

        u = res.get("usage") or {}
        total_prompt_tok += int(u.get("prompt_tokens", 0))
        total_comp_tok += int(u.get("completion_tokens", 0))

        tool_calls = res.get("tool_calls") or []
        content = (res.get("content") or "").strip()

        if not tool_calls:
            return {
                "name": name,
                "model": model,
                "ok": True,
                "elapsed": time.monotonic() - t0,
                "tools": tools_used,
                "prompt_tokens": total_prompt_tok,
                "completion_tokens": total_comp_tok,
                "output": content or "(no output)",
            }

        messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
        for tc in tool_calls:
            fn_name = tc["function"]["name"]
            raw_args = tc["function"].get("arguments") or "{}"
            try:
                fn_args = json.loads(raw_args)
            except json.JSONDecodeError:
                fn_args = {}

            if read_only and fn_name not in READ_ONLY_TOOLS:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": fn_name,
                        "content": f"Tool '{fn_name}' blocked because this subagent is read_only=true.",
                    }
                )
                continue

            tools_used += 1
            _ok, _summary, detailed = executor.execute(fn_name, fn_args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": fn_name,
                    "content": detailed[:10000],
                }
            )

    return {
        "name": name,
        "model": model,
        "ok": True,
        "elapsed": time.monotonic() - t0,
        "tools": tools_used,
        "prompt_tokens": total_prompt_tok,
        "completion_tokens": total_comp_tok,
        "output": "(Subagent reached max 10 steps; partial work completed.)",
    }


def execute_subagents(
    tasks: list[dict],
    max_parallel: int,
    api_key: str,
    base_url: str,
    router: SmartRouter,
    cwd: Path,
) -> tuple[bool, str, str, int]:
    """
    Runs subtasks concurrently and returns (all_ok, summary, combined_report, total_tokens).
    """
    tasks = tasks[:6]
    if not tasks:
        return False, "No tasks provided", "Error: tasks list is empty.", 0

    workers = max(1, min(int(max_parallel or 4), len(tasks), 6))

    for i, spec in enumerate(tasks):
        name = str(spec.get("name") or f"agent-{i + 1}")[:24]
        tier = str(spec.get("tier") or "fast")
        resolved = _resolve_subagent_model(router, tier)
        mode_tag = "ro" if spec.get("read_only", True) else "rw"
        goal = " ".join(str(spec.get("task") or "").split())
        if len(goal) > 58:
            goal = goal[:55] + "…"
        print(f"  {GRAY}├─{RESET} {CYAN}[{name}]{RESET} {DIM}→ {short_model(resolved)} ({mode_tag}): {goal}{RESET}")

    cancel_ev = threading.Event()
    spinner = Spinner(f"Running {len(tasks)} subagent(s)", hint="Shift+Q to stop")
    spinner.start()

    results: list[dict] = [{} for _ in tasks]
    completed = 0

    try:
        with CancelKeyWatcher(cancel_ev), concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            fut_map = {
                pool.submit(_run_single_subagent, i, spec, api_key, base_url, router, cwd, cancel_ev): i
                for i, spec in enumerate(tasks)
            }
            pending = set(fut_map.keys())
            while pending:
                if cancel_ev.is_set():
                    break
                done, pending = concurrent.futures.wait(pending, timeout=0.1, return_when=concurrent.futures.FIRST_COMPLETED)
                for f in done:
                    idx = fut_map[f]
                    try:
                        results[idx] = f.result()
                    except Exception as e:
                        results[idx] = {
                            "name": tasks[idx].get("name", f"agent-{idx + 1}"),
                            "model": "unknown",
                            "ok": False,
                            "elapsed": 0.0,
                            "tools": 0,
                            "prompt_tokens": 0,
                            "completion_tokens": 0,
                            "output": f"Subagent exception: {e}",
                        }
                    completed += 1
                    spinner.label = f"Running subagents ({completed}/{len(tasks)} done)"
    except KeyboardInterrupt:
        cancel_ev.set()
    finally:
        spinner.stop()

    total_tok = 0
    ok_count = 0
    report_blocks: list[str] = []

    for i, r in enumerate(results):
        if not r:
            r = {
                "name": tasks[i].get("name", f"agent-{i + 1}"),
                "model": "cancelled",
                "ok": False,
                "elapsed": 0.0,
                "tools": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "output": "Cancelled before completion.",
            }
        pt = int(r.get("prompt_tokens", 0))
        ct = int(r.get("completion_tokens", 0))
        tok = pt + ct
        if tok > 0:
            record_usage(r["model"], pt, ct, tok)
            total_tok += tok

        ok = bool(r.get("ok"))
        if ok:
            ok_count += 1
        icon = f"{NV_GREEN}✓{RESET}" if ok else f"{RED}✗{RESET}"
        print(
            f"  {GRAY}⎿{RESET}  {icon} {NV_LIME}{r['name']}{RESET} "
            f"{DIM}({short_model(r['model'])} · {r['elapsed']:.1f}s · {r['tools']} tools · {fmt_tokens(tok)} tok){RESET}"
        )
        report_blocks.append(
            f"=== Subagent: {r['name']} | model: {r['model']} | status: {'ok' if ok else 'error'} | time: {r['elapsed']:.1f}s ===\n{r['output']}"
        )

    summary = f"{ok_count}/{len(tasks)} subagents finished ({fmt_tokens(total_tok)} tok)"
    return ok_count > 0, summary, "\n\n".join(report_blocks), total_tok
