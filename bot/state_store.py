"""Load and save state.json, daily counters, and the health monitor bookkeeping."""
import json
import os
from datetime import timedelta

from .models import Item
from .utils import from_iso, log, now_utc, to_iso


def empty_state():
    return {
        "version": 1,
        "processed": {},          # url -> time first handled
        "queue": [],              # confirmed items waiting to be posted
        "waiting": [],            # important items still waiting for a confirming source
        "recent_published": [],   # {title, title_fa, at}
        "posted": {"date": "", "total": 0, "topics": {}, "edu": 0},
        "inbox": {"offset": 0, "drafts": {}},   # admin messages to the bot
        "edu": {"used": [], "last_kind": "", "last_try_at": ""},   # educational posts
        "gemini": {"date": "", "calls": 0, "consecutive_failures": 0},
        "ai_images": {"date": "", "count": 0},
        "last_post_at": "",
        "last_fetch_at": "",
        "next_gap_minutes": 0,
        "health": {"sources": {}, "alerts": {"date": "", "count": 0, "keys": []},
                   "first_run_at": "", "activity_since_post": False},
    }


def _repair(default, loaded):
    """Keep loaded values only when they have the same type as the default."""
    if isinstance(default, dict) and default:
        loaded = loaded if isinstance(loaded, dict) else {}
        return {key: _repair(value, loaded.get(key)) for key, value in default.items()}
    if isinstance(default, bool):
        return loaded if isinstance(loaded, bool) else default
    if isinstance(default, int):
        return loaded if isinstance(loaded, int) and not isinstance(loaded, bool) else default
    return loaded if isinstance(loaded, type(default)) else default


def load_state(path="state.json"):
    """Never raises: a missing or broken file gives a clean state."""
    loaded = {}
    try:
        with open(path, encoding="utf-8-sig") as handle:
            loaded = json.load(handle)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError) as error:
        log("state.json is unreadable (%s), starting fresh" % type(error).__name__)
    state = _repair(empty_state(), loaded)
    for key in ("queue", "waiting"):
        items = [Item.from_dict(entry) for entry in state[key]]
        state[key] = [i for i in items if i is not None]
    state["recent_published"] = [
        r for r in state["recent_published"]
        if isinstance(r, dict) and all(isinstance(r.get(k, ""), str) for k in ("title", "title_fa", "at"))]
    state["processed"] = {k: v for k, v in state["processed"].items() if isinstance(v, str)}
    state["health"]["sources"] = {
        name: value for name, value in state["health"]["sources"].items()
        if isinstance(value, dict) and isinstance(value.get("failures"), int)}
    state["health"]["alerts"]["keys"] = [k for k in state["health"]["alerts"]["keys"] if isinstance(k, str)]
    state["edu"]["used"] = [u for u in state["edu"]["used"] if isinstance(u, str)]
    state["posted"]["topics"] = {k: v for k, v in state["posted"]["topics"].items() if isinstance(v, int)}
    return state


def save_state(state, path="state.json"):
    data = dict(state)
    data["queue"] = [i.to_dict() for i in state["queue"]]
    data["waiting"] = [i.to_dict() for i in state["waiting"]]
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(temporary, path)   # never leaves a half-written file


def roll_over_day(state, now):
    """Reset the posting counters at UTC midnight."""
    today = now.strftime("%Y-%m-%d")
    if state["posted"]["date"] != today:
        state["posted"] = {"date": today, "total": 0, "topics": {}, "edu": 0}


def mark_processed(state, item, now):
    for url in item.all_urls():
        state["processed"].setdefault(url, to_iso(now))


def prune(state, cfg, now):
    oldest_processed = now - timedelta(days=cfg["state"]["processed_keep_days"])
    state["processed"] = {u: t for u, t in state["processed"].items()
                          if (from_iso(t) or now) >= oldest_processed}
    oldest_recent = now - timedelta(hours=cfg["dedupe"]["recent_published_hours"])
    state["recent_published"] = [r for r in state["recent_published"]
                                 if (from_iso(r.get("at")) or oldest_recent) > oldest_recent]
    oldest_waiting = now - timedelta(hours=cfg["limits"]["max_age_hours"])
    state["waiting"] = [i for i in state["waiting"]
                        if (from_iso(i.added_at) or oldest_waiting) > oldest_waiting][-60:]


def record_source_health(state, results):
    known = state["health"]["sources"]
    updated = {}
    for name, ok in results.items():
        old = known.get(name, {"failures": 0, "alerted": False})
        updated[name] = {"failures": 0, "alerted": False} if ok else \
            {"failures": old["failures"] + 1, "alerted": bool(old.get("alerted"))}
    state["health"]["sources"] = updated


def window_hours_between(start, end, cfg):
    """Hours between two moments that fall inside the posting window."""
    from .publisher import in_window

    start = max(start, end - timedelta(days=3))
    step = timedelta(minutes=15)
    count = 0
    while start + step <= end:
        if in_window(start, cfg):
            count += 1
        start += step
    return count / 4


def collect_alerts(state, cfg, gemini, now):
    """Return a list of (key, message) that should be sent to the admin now."""
    settings, health, alerts = cfg["health"], state["health"], []
    for name, record in health["sources"].items():
        if record["failures"] >= settings["source_failure_runs"] and not record.get("alerted"):
            alerts.append(("source:" + name, "AUREX: source '%s' failed %d runs in a row."
                           % (name, record["failures"])))
    if gemini is not None and gemini.cap_hit:
        alerts.append(("gemini_cap", "AUREX: Gemini daily call cap reached."))
    if state["gemini"]["consecutive_failures"] >= settings["gemini_failures_alert"]:
        alerts.append(("gemini_fail", "AUREX: Gemini is failing repeatedly. Check the key, quota and model."))
    from .publisher import in_window

    since = from_iso(state["last_post_at"]) or from_iso(health["first_run_at"]) or now
    if (cfg["posting"]["enabled"] and in_window(now, cfg) and health["activity_since_post"]
            and window_hours_between(since, now, cfg) >= settings["no_post_hours"]):
        alerts.append(("no_post", "AUREX: nothing was published for %d hours in the posting window."
                       % settings["no_post_hours"]))
    return alerts


def send_alerts(state, cfg, alerts, send, now=None):
    """`send(message)` returns True on success. Limits: each key once a day, few per day."""
    now = now or now_utc()
    book = state["health"]["alerts"]
    today = now.strftime("%Y-%m-%d")
    if book["date"] != today:
        book.update({"date": today, "count": 0, "keys": []})
    for key, message in alerts:
        if key in book["keys"] or book["count"] >= cfg["health"]["max_alerts_per_day"]:
            continue
        if not send(message):
            continue
        book["keys"].append(key)
        book["count"] += 1
        if key.startswith("source:"):
            state["health"]["sources"][key[7:]]["alerted"] = True
