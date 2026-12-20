import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

from bot.utils import normalize_text, parse_iso

STATE_PATH = Path("state.json")
RECENT_PUBLISHED_TTL_HOURS = 48


def _empty_state() -> dict:
    return {
        "last_run": None,
        "processed": {},
        "gemini_usage": {"date": None, "count": 0},
        "recent_published": [],
        "queue": [],
    }


def load_state() -> dict:
    """Load state.json safely. Missing keys are filled in; unknown keys are kept."""
    state = _empty_state()

    if not STATE_PATH.exists():
        return state

    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        print(f"[WARN] Could not read state.json ({exc}); starting fresh.")
        return state

    if not isinstance(data, dict):
        print("[WARN] state.json is not an object; starting fresh.")
        return state

    # Preserve unknown keys, then make sure our required keys exist.
    merged = dict(data)
    merged.setdefault("last_run", None)
    if not isinstance(merged.get("processed"), dict):
        merged["processed"] = {}
    usage = merged.get("gemini_usage")
    if not isinstance(usage, dict):
        usage = {"date": None, "count": 0}
    usage.setdefault("date", None)
    usage.setdefault("count", 0)
    merged["gemini_usage"] = usage
    if not isinstance(merged.get("recent_published"), list):
        merged["recent_published"] = []
    if not isinstance(merged.get("queue"), list):
        merged["queue"] = []

    return merged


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
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    recent = state.get("recent_published", [])
    kept = []

    for entry in recent:
        if not isinstance(entry, dict):
            continue
        parsed = parse_iso(entry.get("timestamp", ""))
        if parsed and parsed >= cutoff:
            kept.append(entry)

    state["recent_published"] = kept


def add_recent_published(
    state: dict,
    title: str,
    title_fa: str,
    when: datetime = None,
) -> None:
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


def add_to_queue(state: dict, queued_item: dict) -> None:
    """Append an item to the persistent queue (dedupe by id)."""
    queue = state.setdefault("queue", [])
    for existing in queue:
        if existing.get("id") == queued_item.get("id"):
            return
    queue.append(queued_item)


def prune_queue(state: dict, max_age_hours: int) -> list:
    """Drop queued items older than max_age_hours. Returns the dropped list."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    queue = state.get("queue", [])
    kept = []
    dropped = []

    for entry in queue:
        if not isinstance(entry, dict):
            continue
        queued_at = parse_iso(entry.get("queued_at", ""))
        if queued_at and queued_at >= cutoff:
            kept.append(entry)
        else:
            dropped.append(entry)

    state["queue"] = kept
    return dropped
