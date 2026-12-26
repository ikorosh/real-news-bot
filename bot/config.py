"""Load config.yaml. Every missing or wrongly typed value falls back to a safe default."""
import copy

import yaml

from .utils import is_web_url, log

DEFAULTS = {
    "gemini": {"model": "gemini-3.1-flash-lite", "seconds_between_calls": 6, "max_calls_per_day": 400,
               "batch_size": 10, "retry_429_wait_seconds": 30, "timeout_seconds": 45},
    "limits": {"max_age_hours": 6, "max_items_per_run": 40, "run_time_budget_seconds": 100,
               "fetch_timeout_seconds": 12, "fetch_workers": 12, "fetch_every_minutes": 25},
    "dedupe": {"similarity_threshold": 0.82, "recent_published_hours": 72},
    "review": {"enabled": True},
    "thresholds": {"per_topic": {"ai_tech": 7},
                   "breaking_threshold": 9},
    "posting": {"enabled": True, "target_per_day": 12, "max_per_day": 15,
                "topic_daily_caps": {},
                "window_utc_start": 4, "window_utc_end": 21,
                "min_gap_minutes": 35, "max_gap_minutes": 110, "queue_max_age_hours": 12,
                "reply_updates": True, "schedule": [], "schedule_utc_offset_minutes": 210},
    "publishing": {"signature": ".\n@aurextec", "source_label": "📎Source:", "link_preview": True,
                   "company_hashtags": [], "update_label": "آپدیت"},
    "media": {"enabled": True, "min_importance_for_media": 6, "max_page_lookups_per_run": 6},
    "ai_images": {"enabled": False, "account_id": "", "model": "@cf/black-forest-labs/flux-2-klein-9b",
                  "width": 1280, "height": 720, "max_per_day": 7, "watermark": "AUREX"},
    "inbox": {"enabled": False, "admin_username": "", "draft_keep_hours": 48},
    "edu": {"enabled": False, "max_per_day": 3, "retry_minutes": 30, "tip_sources": []},
    "health": {"source_failure_runs": 12, "no_post_hours": 10, "gemini_failures_alert": 5,
               "max_alerts_per_day": 5},
    "state": {"processed_keep_days": 7},
    "emoji_fallback": {"politics": "🌍", "war": "⚔️", "economy": "🌍", "technology": "💻",
                       "ai": "🤖", "science": "🔬", "health": "🦠", "world": "🌍"},
    "sources": [],
}

TIERS = ("official", "media", "persian", "signal", "world")


def _merge(default, user, path=""):
    result = copy.deepcopy(default)
    if not isinstance(user, dict):
        return result
    for key, value in user.items():
        if key not in result:
            result[key] = value
            continue
        base = result[key]
        name = path + str(key)
        if isinstance(base, dict):
            result[key] = _merge(base, value, name + ".")
        elif isinstance(base, bool):
            good = isinstance(value, bool)
            result[key] = value if good else base
        else:
            if isinstance(base, (int, float)):
                good = isinstance(value, (int, float)) and not isinstance(value, bool)
            else:
                good = isinstance(value, type(base))
            result[key] = value if good else base
        if not isinstance(base, dict) and result[key] != value:
            log("config.yaml: '%s' has a wrong type, using the default" % name)
    return result


def _clean_sources(raw):
    sources = []
    for entry in raw if isinstance(raw, list) else []:
        if not (isinstance(entry, dict) and entry.get("name") and is_web_url(entry.get("url"))
                and entry.get("tier") in TIERS):
            log("config.yaml: skipping a broken source entry: %r" % (entry,))
            continue
        source = dict(entry)
        source["name"] = str(source["name"])
        limit = source.get("max_items_per_run", 6)
        source["max_items_per_run"] = limit if isinstance(limit, int) and limit > 0 else 6
        sources.append(source)
    return sources


def load_config(path="config.yaml"):
    with open(path, encoding="utf-8-sig") as handle:
        raw = yaml.safe_load(handle) or {}
    cfg = _merge(DEFAULTS, raw)
    cfg["sources"] = _clean_sources(cfg.get("sources"))
    return cfg
