cat << 'EOF' > ~/nvchat/nvchat_cli/usage.py
import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from .config import CONFIG_DIR, USAGE_FILE


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}k"
    if n >= 1_000:
        return f"{n / 1_000:.2f}k"
    return str(n)


def load_usage() -> dict:
    if USAGE_FILE.exists():
        try:
            data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("daily", {})
                data.setdefault("models", {})
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"daily": {}, "models": {}}


def save_usage(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    USAGE_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def record_usage(model: str, prompt_tokens: int, completion_tokens: int, total_tokens: int | None = None) -> None:
    total = total_tokens if (total_tokens and total_tokens > 0) else (prompt_tokens + completion_tokens)
    if total <= 0:
        return
    data = load_usage()
    today_key = date.today().isoformat()
    day_entry = data["daily"].setdefault(
        today_key, {"tokens": 0, "prompt": 0, "completion": 0, "requests": 0}
    )
    day_entry["tokens"] += int(total)
    day_entry["prompt"] += int(prompt_tokens)
    day_entry["completion"] += int(completion_tokens)
    day_entry["requests"] += 1

    if model:
        data["models"][model] = data["models"].get(model, 0) + int(total)

    save_usage(data)


def compute_stats() -> dict:
    data = load_usage()
    daily: dict[str, dict] = data.get("daily", {})
    models: dict[str, int] = data.get("models", {})

    today = date.today()
    cur_week_key = f"{today.isocalendar().year}-W{today.isocalendar().week:02d}"
    cur_month_key = today.strftime("%Y-%m")
    cur_year_key = today.strftime("%Y")

    weekly_totals: dict[str, int] = defaultdict(int)
    monthly_totals: dict[str, int] = defaultdict(int)
    yearly_totals: dict[str, int] = defaultdict(int)

    all_time_tokens = 0
    all_time_requests = 0
    peak_day = ("—", 0)
    active_dates: set[date] = set()

    for d_str, entry in daily.items():
        toks = int(entry.get("tokens", 0))
        reqs = int(entry.get("requests", 0))
        if toks <= 0:
            continue
        try:
            d_obj = date.fromisoformat(d_str)
        except ValueError:
            continue

        active_dates.add(d_obj)
        all_time_tokens += toks
        all_time_requests += reqs

        if toks > peak_day[1]:
            peak_day = (d_str, toks)

        iso = d_obj.isocalendar()
        w_key = f"{iso.year}-W{iso.week:02d}"
        m_key = d_obj.strftime("%Y-%m")
        y_key = d_obj.strftime("%Y")

        weekly_totals[w_key] += toks
        monthly_totals[m_key] += toks
        yearly_totals[y_key] += toks

    peak_week = max(weekly_totals.items(), key=lambda x: x[1], default=("—", 0))
    peak_month = max(monthly_totals.items(), key=lambda x: x[1], default=("—", 0))
    peak_year = max(yearly_totals.items(), key=lambda x: x[1], default=("—", 0))

    # Format peak month nicely (e.g. "2026-12 (Dec 2026)")
    if peak_month[0] != "—":
        try:
            pm_label = datetime.strptime(peak_month[0], "%Y-%m").strftime("%b %Y")
            peak_month = (f"{peak_month[0]} ({pm_label})", peak_month[1])
        except ValueError:
            pass

    # Current streak (counting today, or starting yesterday if today is 0 so far)
    streak = 0
    cursor = today if today in active_dates else (today - timedelta(days=1))
    while cursor in active_dates:
        streak += 1
        cursor -= timedelta(days=1)

    today_entry = daily.get(today.isoformat(), {})
    return {
        "daily": daily,
        "models": sorted(models.items(), key=lambda x: x[1], reverse=True),
        "today_tokens": int(today_entry.get("tokens", 0)),
        "today_requests": int(today_entry.get("requests", 0)),
        "week_tokens": weekly_totals.get(cur_week_key, 0),
        "month_tokens": monthly_totals.get(cur_month_key, 0),
        "year_tokens": yearly_totals.get(cur_year_key, 0),
        "all_time_tokens": all_time_tokens,
        "all_time_requests": all_time_requests,
        "active_days": len(active_dates),
        "streak": streak,
        "peak_day": peak_day,
        "peak_week": peak_week,
        "peak_month": peak_month,
        "peak_year": peak_year,
    }
EOF
