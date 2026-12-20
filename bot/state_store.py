import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

from bot.utils import normalize_text, parse_iso

STATE_PATH = Path("state.json")
RECENT_PUBLISHED_TTL_HOURS = 48


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {
            "last_run": None,
            "processed": {},
            "gemini_usage": {"date": None, "count": 0},
            "recent_published": [],
        }

    with open(STATE_PATH, "r", encoding="utf-8") as f:
        state = json.load(f)

    state.setdefault("last_run", None)
    state.setdefault("processed", {})
    state.setdefault("gemini_usage", {"date": None, "count": 0})
    state.setdefault("recent_published", [])
    return state


def save_state(state: dict) -> None:
    temp_path = STATE_PATH.with_suffix(".json.tmp")
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(temp_path, STATE_PATH)


def prune_processed(state: dict, days: int = 7) -> None:
    """Remove processed URLs older than N days."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    processed = state.get("processed", {})
    kept = {}

    for url, timestamp in processed.items():
        parsed = parse_iso(timestamp)
        if parsed and parsed >= cutoff:
            kept[url] = timestamp

    state["processed"] = kept


def prune_recent_published(state: dict, hours: int = RECENT_PUBLISHED_TTL_HOURS) -> None:
    """Remove recently-published entries older than N hours."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    recent = state.get("recent_published", [])
    kept = []

    for entry in recent:
        parsed = parse_iso(entry.get("timestamp", ""))
        if parsed and parsed >= cutoff:
            kept.append(entry)

    state["recent_published"] = kept


def add_recent_published(
    state: dict,
    title: str,
    title_fa: str,
    when: datetime | None = None,
) -> None:
    """Record a published item so future runs can skip near-duplicates."""
    if when is None:
        when = datetime.now(timezone.utc)

    state.setdefault("recent_published", []).append(
        {
            "title_norm": normalize_text(title),
            "title_fa_norm": normalize_text(title_fa) if title_fa else "",
            "timestamp": when.isoformat(),
        }
    )


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_gemini_calls_today(state: dict) -> int:
    usage = state.setdefault("gemini_usage", {"date": None, "count": 0})
    if usage.get("date") != _today_utc():
        usage["date"] = _today_utc()
        usage["count"] = 0
    return int(usage.get("count", 0))


def increment_gemini_calls(state: dict, amount: int = 1) -> None:
    usage = state.setdefault("gemini_usage", {"date": None, "count": 0})
    if usage.get("date") != _today_utc():
        usage["date"] = _today_utc()
        usage["count"] = 0
    usage["count"] = int(usage.get("count", 0)) + amount
