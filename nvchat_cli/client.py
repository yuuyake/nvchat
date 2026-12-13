import json
import threading
import urllib.error
import urllib.request
from typing import Callable


def fetch_models(api_key: str, base_url: str, search: str = "") -> list[str]:
    url = f"{base_url.rstrip('/')}/models"
    headers = {
        "Accept": "application/json",
        "User-Agent": "nvchat-cli/2.2",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} fetching models: {body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error: {e.reason}") from e

    models = sorted(item["id"] for item in data.get("data", []) if "id" in item)
    if search:
        s = search.lower()
        models = [m for m in models if s in m.lower()]
    return models


def _format_http_error(e: urllib.error.HTTPError) -> str:
    body = e.read().decode("utf-8", errors="replace")
    try:
        err_json = json.loads(body)
        detail = err_json.get("detail") or err_json.get("error", {}).get("message") or body
    except json.JSONDecodeError:
        detail = body
    return f"HTTP {e.code}: {detail}"


def _estimate_prompt_tokens(messages: list[dict]) -> int:
    chars = 0
    for m in messages:
        c = m.get("content") or ""
        if isinstance(c, list):
            for part in c:
                if isinstance(part, dict):
                    chars += len(part.get("text", ""))
                    if part.get("type") == "image_url":
                        chars += 2400
        else:
            chars += len(str(c))
    return max(1, chars // 4)


def chat_completion(
    api_key: str,
    base_url: str,
    model: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    temperature: float = 0.5,
    max_tokens: int = 8192,
    stream: bool = True,
    enable_thinking: bool = True,
    on_thinking: Callable[[str], None] | None = None,
    on_content: Callable[[str], None] | None = None,
    timeout: int = 180,
    cancel_event: threading.Event | None = None,
    _include_usage: bool = True,
) -> dict:
    """
    Calls OpenAI-compatible NVIDIA NIM /chat/completions endpoint.
    Returns {"content": str, "reasoning": str, "tool_calls": list[dict], "usage": dict, "finish_reason": str, "cancelled": bool}.
    """
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if stream and _include_usage:
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if not enable_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
            "User-Agent": "nvchat-cli/2.2",
        },
        method="POST",
    )

    if not stream:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(_format_http_error(e)) from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Network error: {e.reason}") from e

        if cancel_event and cancel_event.is_set():
            return {"content": "", "reasoning": "", "tool_calls": [], "usage": {}, "finish_reason": "cancelled", "cancelled": True}

        choice0 = data.get("choices", [{}])[0]
        msg = choice0.get("message", {})
        finish_reason = choice0.get("finish_reason") or ""
        reasoning = msg.get("reasoning_content") or ""
        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls") or []
        usage = data.get("usage") or {}
        if not usage:
            p_tok = _estimate_prompt_tokens(messages)
            c_tok = max(1, (len(content) + len(reasoning)) // 4)
            usage = {"prompt_tokens": p_tok, "completion_tokens": c_tok, "total_tokens": p_tok + c_tok}

        if reasoning and on_thinking:
            on_thinking(reasoning)
        if content and on_content:
            on_content(content)
        return {
            "content": content,
            "reasoning": reasoning,
            "tool_calls": tool_calls,
            "usage": usage,
            "finish_reason": finish_reason,
            "cancelled": False,
        }

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tc_acc: dict[int, dict] = {}
    usage_data: dict = {}
    finish_reason = ""
    was_cancelled = False

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                if cancel_event and cancel_event.is_set():
                    was_cancelled = True
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                    usage_data = chunk["usage"]

                choices = chunk.get("choices")
                if not choices:
                    continue
                if choices[0].get("finish_reason"):
                    finish_reason = choices[0]["finish_reason"]
                delta = choices[0].get("delta") or {}

                r_piece = delta.get("reasoning_content")
                if r_piece:
                    reasoning_parts.append(r_piece)
                    if on_thinking and not (cancel_event and cancel_event.is_set()):
                        on_thinking(r_piece)

                c_piece = delta.get("content")
                if c_piece:
                    content_parts.append(c_piece)
                    if on_content and not (cancel_event and cancel_event.is_set()):
                        on_content(c_piece)

                tc_deltas = delta.get("tool_calls")
                if tc_deltas:
                    for item in tc_deltas:
                        idx = item.get("index", 0)
                        if idx not in tc_acc:
                            tc_acc[idx] = {
                                "id": item.get("id") or f"call_{idx}",
                                "type": item.get("type") or "function",
                                "function": {"name": "", "arguments": ""},
                            }
                        elif item.get("id"):
                            tc_acc[idx]["id"] = item["id"]
                        fn = item.get("function") or {}
                        if fn.get("name"):
                            tc_acc[idx]["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            tc_acc[idx]["function"]["arguments"] += fn["arguments"]

    except urllib.error.HTTPError as e:
        err_str = _format_http_error(e)
        if _include_usage and e.code in (400, 422) and "stream_options" in err_str.lower():
            return chat_completion(
                api_key=api_key,
                base_url=base_url,
                model=model,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=stream,
                enable_thinking=enable_thinking,
                on_thinking=on_thinking,
                on_content=on_content,
                timeout=timeout,
                cancel_event=cancel_event,
                _include_usage=False,
            )
        raise RuntimeError(err_str) from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error: {e.reason}") from e

    ordered_calls = [tc_acc[k] for k in sorted(tc_acc.keys())]
    full_content = "".join(content_parts)
    full_reasoning = "".join(reasoning_parts)

    if not usage_data:
        p_tok = _estimate_prompt_tokens(messages)
        tc_chars = sum(len(json.dumps(tc)) for tc in ordered_calls)
        c_tok = max(1, (len(full_content) + len(full_reasoning) + tc_chars) // 4)
        usage_data = {"prompt_tokens": p_tok, "completion_tokens": c_tok, "total_tokens": p_tok + c_tok}

    return {
        "content": full_content,
        "reasoning": full_reasoning,
        "tool_calls": ordered_calls,
        "usage": usage_data,
        "finish_reason": finish_reason,
        "cancelled": was_cancelled,
    }
    
