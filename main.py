import random
import time
from datetime import timedelta
from difflib import SequenceMatcher

from bot.config import load_config, validate_secrets
from bot.dedupe import deduplicate, is_recent_duplicate
from bot.gemini_client import (
    CATEGORIES,
    analyze_batch,
    group_same_events,
    safe_int,
)
from bot.models import NewsItem, SourceRef
from bot.publisher import publish_item, wait_jitter
from bot.sources import fetch_all
from bot.state_store import (
    add_recent_published,
    add_to_queue,
    get_gemini_calls_today,
    increment_gemini_calls,
    load_state,
    prune_processed,
    prune_queue,
    prune_recent_published,
    save_state,
)
from bot.utils import is_single_emoji, normalize_text, parse_iso, utc_now


def _display_title(item: NewsItem) -> str:
    return item.title_fa if getattr(item, "title_fa", "") else item.title


def _threshold_for(item: NewsItem, config: dict) -> int:
    thresholds = config.get("thresholds", {})
    base = int(thresholds.get("min_importance", 7))
    per_category = thresholds.get("per_category", {}) or {}
    if item.category in per_category:
        base = int(per_category[item.category])
    if item.is_single_source_telegram():
        base = max(base, int(thresholds.get("single_source_telegram", 8)))
    return base


def _queue_entry_matches(
    entry: dict, title: str, title_fa: str, threshold: float
) -> bool:
    """
    True if the queued entry's title or title_fa is similar to the given
    title or title_fa (SequenceMatcher on normalized text, >= threshold).
    """
    candidates = []
    if title:
        candidates.append(normalize_text(title))
    if title_fa:
        candidates.append(normalize_text(title_fa))

    if not candidates:
        return False

    stored = []
    stored_title = entry.get("title", "")
    stored_title_fa = entry.get("title_fa", "")
    if stored_title:
        stored.append(normalize_text(stored_title))
    if stored_title_fa:
        stored.append(normalize_text(stored_title_fa))

    if not stored:
        return False

    for candidate in candidates:
        for s in stored:
            if SequenceMatcher(None, candidate, s).ratio() >= threshold:
                return True

    return False


def _merge_sources_into_entry(entry: dict, item: NewsItem) -> None:
    """Merge item's sources (no duplicate URLs) into a queued entry dict."""
    existing = entry.setdefault("sources", [])
    existing_urls = {s.get("url") for s in existing}

    for source in item.sources:
        if source.url and source.url not in existing_urls:
            existing.append(
                {
                    "name": source.name,
                    "url": source.url,
                    "source_type": source.source_type,
                    "language": source.language,
                }
            )
            existing_urls.add(source.url)


def _copy_media_if_missing(entry: dict, item: NewsItem) -> None:
    """Copy media from item into the queued entry if the entry has none."""
    if not entry.get("video_url") and item.video_url:
        entry["video_url"] = item.video_url
    if not entry.get("image_url") and item.image_url:
        entry["image_url"] = item.image_url


def main() -> None:
    config = load_config()
    validate_secrets(config)

    state = load_state()
    prune_processed(state)
    prune_recent_published(state)

    posting_cfg = config.get("posting", {})
    publishing_cfg = config.get("publishing", {})
    media_cfg = config.get("media", {})

    similarity_threshold = float(
        config.get("thresholds", {}).get("similarity_threshold", 0.82)
    )
    max_age_hours = int(config.get("limits", {}).get("max_age_hours", 6))
    max_items_per_run = int(config.get("limits", {}).get("max_items_per_run", 40))
    queue_max_age = int(posting_cfg.get("queue_max_age_hours", 8))

    # Drop stale queued items first so they are never published.
    stale_queue = prune_queue(state, queue_max_age)
    if stale_queue:
        print(f"[INFO] Dropped {len(stale_queue)} stale queued item(s).")
        now_iso = utc_now().isoformat()
        for entry in stale_queue:
            for source in entry.get("sources", []):
                url = source.get("url")
                if url:
                    state["processed"][url] = now_iso

    print("[INFO] Fetching sources...")
    all_items = fetch_all(config)
    print(f"[INFO] Fetched {len(all_items)} raw items.")

    # Age filter (UTC)
    age_cutoff = utc_now() - timedelta(hours=max_age_hours)
    all_items = [item for item in all_items if item.published >= age_cutoff]
    print(f"[INFO] After age filter (> {max_age_hours}h): {len(all_items)} items.")

    # Skip already-processed URLs (including anything currently in the queue)
    processed_urls = set(state.get("processed", {}).keys())
    for entry in state.get("queue", []):
        for source in entry.get("sources", []):
            url = source.get("url")
            if url:
                processed_urls.add(url)

    all_items = [
        item
        for item in all_items
        if not any(s.url in processed_urls for s in item.sources)
    ]
    print(f"[INFO] After processed-URL filter: {len(all_items)} items.")

    # Within-run deduplication
    merged_items = deduplicate(all_items, similarity_threshold)
    print(f"[INFO] After deduplication: {len(merged_items)} items.")

    # Cross-run duplicate check BEFORE analysis (title only)
    recent = state["recent_published"]
    pre_dup_dropped: list[NewsItem] = []
    to_analyze: list[NewsItem] = []
    for item in merged_items:
        if is_recent_duplicate(item.title, "", recent, similarity_threshold):
            pre_dup_dropped.append(item)
        else:
            to_analyze.append(item)
    if pre_dup_dropped:
        print(
            f"[INFO] Dropped {len(pre_dup_dropped)} item(s) as recent duplicates "
            f"(pre-analysis)."
        )

    # Sort newest first and cap items per run
    to_analyze.sort(key=lambda i: i.published, reverse=True)
    if len(to_analyze) > max_items_per_run:
        print(
            f"[INFO] Truncating to {max_items_per_run} newest items; "
            f"{len(to_analyze) - max_items_per_run} deferred to next run."
        )
        to_analyze = to_analyze[:max_items_per_run]

    # Gemini analysis
    analyzed = analyze_items(to_analyze, config, state)
    print(f"[INFO] Items analyzed by Gemini: {len(analyzed)}")

    # Cross-run duplicate check AFTER analysis (title_fa now available)
    post_dup_dropped: list[NewsItem] = []
    filtered: list[NewsItem] = []
    for item in analyzed:
        if is_recent_duplicate(item.title, item.title_fa, recent, similarity_threshold):
            post_dup_dropped.append(item)
        else:
            filtered.append(item)
    if post_dup_dropped:
        print(
            f"[INFO] Dropped {len(post_dup_dropped)} item(s) as recent duplicates "
            f"(post-analysis)."
        )

    # Split into items that pass the posting threshold vs. not
    passing: list[NewsItem] = []
    skipped_low: list[NewsItem] = []
    for item in filtered:
        if item.importance == 0:
            skipped_low.append(item)
            continue
        if item.importance >= _threshold_for(item, config):
            passing.append(item)
        else:
            print(
                f"[INFO] Skipped low importance ({item.importance}): "
                f"{_display_title(item)[:80]}"
            )
            skipped_low.append(item)

    # Same-event grouping (one extra Gemini call, before queueing)
    surviving, grouped_dropped = group_candidates(passing, config, state)

    # Enqueue survivors (never enqueue twice; merge into similar queued items)
    queued_now = 0
    merged_into_queue: list[NewsItem] = []
    existing_queue_ids = {e.get("id") for e in state.get("queue", [])}

    for item in surviving:
        if item.id in existing_queue_ids:
            continue
        if is_recent_duplicate(
            item.title, item.title_fa, state["recent_published"], similarity_threshold
        ):
            print(
                f"[INFO] Skipped (already recently published): "
                f"{_display_title(item)[:80]}"
            )
            skipped_low.append(item)
            continue

        # Check against the existing queue for a same-event duplicate.
        matched_entry = None
        for entry in state.get("queue", []):
            if _queue_entry_matches(
                entry, item.title, item.title_fa, similarity_threshold
            ):
                matched_entry = entry
                break

        if matched_entry is not None:
            _merge_sources_into_entry(matched_entry, item)
            _copy_media_if_missing(matched_entry, item)
            print(
                f"[INFO] Merged into queued duplicate: {_display_title(item)[:80]}"
            )
            merged_into_queue.append(item)
            continue

        entry = item.to_queue_dict()
        entry["queued_at"] = utc_now().isoformat()
        add_to_queue(state, entry)
        queued_now += 1
        existing_queue_ids.add(item.id)

    print(f"[INFO] Queued {queued_now} new item(s). Queue size: {len(state['queue'])}.")

    # Mark analyzed-and-done items as processed so they are never re-analyzed.
    now_iso = utc_now().isoformat()
    for item in (
        skipped_low
        + pre_dup_dropped
        + post_dup_dropped
        + grouped_dropped
        + merged_into_queue
    ):
        for source in item.sources:
            state["processed"][source.url] = now_iso

    # Publishing
    published_count = 0
    if config.get("dry_run"):
        published_count = publish_from_queue(config, state, simulate=True)
    else:
        published_count = publish_from_queue(config, state, simulate=False)

    # last_run is informational only.
    state["last_run"] = utc_now().isoformat()

    prune_processed(state)
    prune_recent_published(state)

    if config["dry_run"]:
        print("[INFO] DRY_RUN=1: state.json was NOT saved.")
    else:
        save_state(state)
        print("[INFO] state.json saved.")

    print(
        f"[SUMMARY] published={published_count} queued_now={queued_now} "
        f"merged_into_queue={len(merged_into_queue)} skipped={len(skipped_low)} "
        f"pre_dup={len(pre_dup_dropped)} post_dup={len(post_dup_dropped)} "
        f"grouped_dropped={len(grouped_dropped)} "
        f"queue_size={len(state.get('queue', []))}"
    )


def analyze_items(items: list, config: dict, state: dict) -> list:
    gemini_cfg = config.get("gemini", {})
    batch_size = int(gemini_cfg.get("batch_size", 10))
    max_calls = int(gemini_cfg.get("max_calls_per_day", 400))
    model = gemini_cfg.get("model", "gemini-3.1-flash-lite")
    api_key = config["gemini_api_key"]
    seconds_between = int(gemini_cfg.get("seconds_between_calls", 6))
    fallback_emojis = config.get("emoji_fallback", {})

    used_today = get_gemini_calls_today(state)
    remaining_calls = max(0, max_calls - used_today)

    if remaining_calls == 0:
        print("[WARN] Gemini daily call cap reached; no items analyzed.")
        return []

    max_items = remaining_calls * batch_size
    to_process = items[:max_items]

    if len(items) > max_items:
        print(
            f"[WARN] Gemini cap allows {max_items} items this run; "
            f"{len(items) - max_items} item(s) will be retried next run."
        )

    results: list = []
    batch_starts = list(range(0, len(to_process), batch_size))

    for idx, start in enumerate(batch_starts):
        batch = to_process[start : start + batch_size]
        print(f"[INFO] Gemini batch {idx + 1}/{len(batch_starts)}: {len(batch)} items")

        data = analyze_batch(batch, api_key, model, fallback_emojis)
        increment_gemini_calls(state, 1)

        if data is None:
            print("[WARN] Gemini batch failed; items will be retried next run.")
        else:
            results.extend(data)

        is_last = idx == len(batch_starts) - 1
        if not is_last:
            print(f"[INFO] Waiting {seconds_between}s before next batch.")
            time.sleep(seconds_between)

    by_id = {}
    for result in results:
        if isinstance(result, dict) and result.get("id") is not None:
            by_id[str(result["id"])] = result

    analyzed: list[NewsItem] = []

    for item in to_process:
        result = by_id.get(str(item.id))
        if result is None:
            continue

        importance = safe_int(result.get("importance", 0))
        title_fa = str(result.get("title_fa", "")).strip()
        summary_fa = str(result.get("summary_fa", "")).strip()
        emoji_raw = str(result.get("emoji", "")).strip()

        # Importance 0 items are accepted as analyzed (they will be skipped
        # and marked processed so they are never retried).
        if importance > 0 and (not title_fa or not summary_fa):
            continue

        item.importance = importance
        category = str(result.get("category", "world")).lower()
        item.category = category if category in CATEGORIES else "world"
        item.title_fa = title_fa
        item.summary_fa = summary_fa

        if emoji_raw and is_single_emoji(emoji_raw):
            item.emoji = emoji_raw.strip()
        else:
            item.emoji = ""  # publisher will fall back to the category map

        analyzed.append(item)

    return analyzed


def group_candidates(items: list, config: dict, state: dict):
    """
    One extra Gemini call that groups same-event candidates.
    Returns (surviving, dropped). Merges sources and media into the survivor.
    """
    if len(items) < 2:
        return items, []

    gemini_cfg = config.get("gemini", {})
    max_calls = int(gemini_cfg.get("max_calls_per_day", 400))
    used_today = get_gemini_calls_today(state)
    if used_today >= max_calls:
        print("[WARN] Gemini daily call cap reached; skipping grouping call.")
        return items, []

    model = gemini_cfg.get("model", "gemini-3.1-flash-lite")
    api_key = config["gemini_api_key"]

    candidates = [
        {
            "id": item.id,
            "title_fa": item.title_fa,
            "category": item.category,
            "sources": [s.name for s in item.sources],
        }
        for item in items
    ]

    groups = group_same_events(candidates, api_key, model)
    increment_gemini_calls(state, 1)

    if not groups:
        return items, []

    by_id = {item.id: item for item in items}
    parent: dict = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for group_ids in groups:
        valid = [i for i in group_ids if i in by_id]
        if len(valid) < 2:
            continue
        for i in valid[1:]:
            union(valid[0], i)

    components: dict = {}
    for item in items:
        root = find(item.id)
        components.setdefault(root, []).append(item)

    surviving: list[NewsItem] = []
    dropped: list[NewsItem] = []

    for component in components.values():
        if len(component) == 1:
            surviving.append(component[0])
            continue

        best = max(component, key=lambda i: (i.importance, len(i.sources)))

        existing_urls = {s.url for s in best.sources}
        for other in component:
            if other is best:
                continue
            for source in other.sources:
                if source.url not in existing_urls:
                    best.sources.append(source)
                    existing_urls.add(source.url)

            # Media merge: keep survivor's; else prefer video, then photo.
            if not best.video_url and other.video_url:
                best.video_url = other.video_url
            if not best.image_url and other.image_url:
                best.image_url = other.image_url

            dropped.append(other)

        surviving.append(best)

    if dropped:
        print(f"[INFO] Grouping merged {len(dropped)} duplicate item(s).")

    return surviving, dropped


def _is_quiet_hour(posting_cfg: dict) -> bool:
    quiet = posting_cfg.get("quiet_hours_utc") or []
    if not quiet:
        return False
    hour = utc_now().hour
    try:
        return int(hour) in [int(h) for h in quiet]
    except Exception:
        return False


def _queue_entry_to_item(entry: dict) -> NewsItem:
    sources = []
    for s in entry.get("sources", []):
        sources.append(
            SourceRef(
                name=s.get("name", ""),
                url=s.get("url", ""),
                source_type=s.get("source_type", "rss"),
                language=s.get("language", "en"),
            )
        )

    published = parse_iso(entry.get("published")) or utc_now()
    return NewsItem(
        id=entry.get("id", ""),
        title=entry.get("title", ""),
        url=entry.get("url", ""),
        text="",
        published=published,
        sources=sources,
        importance=int(entry.get("importance", 0)),
        category=entry.get("category", "world"),
        title_fa=entry.get("title_fa", ""),
        summary_fa=entry.get("summary_fa", ""),
        emoji=entry.get("emoji", ""),
        image_url=entry.get("image_url", ""),
        video_url=entry.get("video_url", ""),
    )


def publish_from_queue(config: dict, state: dict, simulate: bool) -> int:
    """
    Publish up to a random quota from the queue (plus breaking items).
    When simulate=True (DRY_RUN), prints posts but never sends or mutates state.
    """
    posting_cfg = config.get("posting", {})
    min_per_run = int(posting_cfg.get("min_per_run", 1))
    max_per_run = int(posting_cfg.get("max_per_run", 3))
    breaking_threshold = int(posting_cfg.get("breaking_threshold", 9))
    quiet = _is_quiet_hour(posting_cfg)

    queue = state.get("queue", [])
    if not queue:
        print("[INFO] Queue is empty; nothing to publish.")
        return 0

    # Sort: highest importance first, then oldest queued first.
    def sort_key(entry: dict):
        q_at = parse_iso(entry.get("queued_at", ""))
        ts = q_at.timestamp() if q_at else 0
        return (-int(entry.get("importance", 0)), ts)

    queue.sort(key=sort_key)

    if max_per_run < min_per_run:
        max_per_run = min_per_run
    quota = 0 if quiet else random.randint(min_per_run, max_per_run)

    published = 0
    published_ids = set()
    remaining = []

    for entry in queue:
        importance = int(entry.get("importance", 0))
        is_breaking = importance >= breaking_threshold
        can_post = is_breaking or (quota > 0)

        if not can_post:
            remaining.append(entry)
            continue

        item = _queue_entry_to_item(entry)

        if not simulate and published > 0:
            wait_jitter(posting_cfg)

        ok = publish_item(item, config)

        if ok:
            published += 1
            published_ids.add(entry.get("id"))
            if not simulate:
                add_recent_published(
                    state, item.title, item.title_fa
                )
                for source in item.sources:
                    state["processed"][source.url] = utc_now().isoformat()
                print(f"[INFO] Published: {_display_title(item)[:80]}")
            else:
                print(f"[DRY RUN] Published (simulated): {_display_title(item)[:80]}")

            if not is_breaking and quota > 0:
                quota -= 1
        else:
            print(f"[WARN] Post failed; keeping in queue: {_display_title(item)[:80]}")
            remaining.append(entry)

    if not simulate:
        state["queue"] = [e for e in remaining if e.get("id") not in published_ids]
    else:
        # Simulate: don't touch state.queue.
        pass

    return published


if __name__ == "__main__":
    main()
