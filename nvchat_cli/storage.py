cat << 'EOF' > ~/nvchat/nvchat_cli/storage.py
import json
import uuid
from datetime import datetime
from pathlib import Path

from .config import SESSIONS_DIR


def new_session_id() -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    short = uuid.uuid4().hex[:4]
    return f"{ts}_{short}"


def sanitize_messages(messages: list[dict]) -> list[dict]:
    """Strip heavy base64 image payloads before saving conversations to disk."""
    cleaned: list[dict] = []
    for m in messages:
        copy_m = dict(m)
        content = copy_m.get("content")
        if isinstance(content, list):
            text_parts = []
            for item in content:
                if isinstance(item, dict):
                    if item.get("type") == "text":
                        text_parts.append(item.get("text", ""))
                    elif item.get("type") == "image_url":
                        text_parts.append("[screenshot attached during session]")
            copy_m["content"] = "\n".join(p for p in text_parts if p)
        cleaned.append(copy_m)
    return cleaned


def derive_title(messages: list[dict]) -> str:
    for m in messages:
        if m.get("role") == "user":
            c = m.get("content", "")
            if isinstance(c, list):
                c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
            c = " ".join(str(c).split())
            if c and not c.startswith("[Live Desktop Screenshot"):
                return c[:64] + ("…" if len(c) > 64 else "")
    return "Untitled conversation"


def save_session(
    session_id: str,
    messages: list[dict],
    model: str,
    cwd: Path,
    turns: int,
    tools_used: int,
    created_at: str | None = None,
) -> Path:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR / f"{session_id}.json"
    now = datetime.now().isoformat(timespec="seconds")

    if created_at is None and path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            created_at = old.get("created_at", now)
        except Exception:
            created_at = now

    payload = {
        "id": session_id,
        "title": derive_title(messages),
        "created_at": created_at or now,
        "updated_at": now,
        "cwd": str(cwd),
        "model": model,
        "turns": turns,
        "tools_used": tools_used,
        "messages": sanitize_messages(messages),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def list_sessions(limit: int = 20) -> list[dict]:
    if not SESSIONS_DIR.exists():
        return []
    sessions: list[dict] = []
    for fp in SESSIONS_DIR.glob("*.json"):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            sessions.append(
                {
                    "id": data.get("id", fp.stem),
                    "title": data.get("title", "Untitled"),
                    "updated_at": data.get("updated_at", ""),
                    "cwd": data.get("cwd", ""),
                    "turns": data.get("turns", 0),
                    "model": data.get("model", ""),
                }
            )
        except Exception:
            continue
    sessions.sort(key=lambda s: s.get("updated_at", ""), reverse=True)
    return sessions[:limit]


def load_session(identifier: str = "") -> dict | None:
    sessions = list_sessions(limit=200)
    if not sessions:
        return None

    target_id = ""
    if not identifier:
        target_id = sessions[0]["id"]
    elif identifier.isdigit():
        idx = int(identifier) - 1
        if 0 <= idx < len(sessions):
            target_id = sessions[idx]["id"]
    else:
        for s in sessions:
            if s["id"] == identifier or s["id"].startswith(identifier):
                target_id = s["id"]
                break

    if not target_id:
        return None
    fp = SESSIONS_DIR / f"{target_id}.json"
    if not fp.exists():
        return None
    return json.loads(fp.read_text(encoding="utf-8"))


def delete_session(identifier: str) -> str | None:
    loaded = load_session(identifier)
    if not loaded:
        return None
    fp = SESSIONS_DIR / f"{loaded['id']}.json"
    if fp.exists():
        fp.unlink()
        return loaded["id"]
    return None
EOF
