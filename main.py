import time
from datetime import timedelta

from bot.config import load_config, validate_secrets
from bot.dedupe import deduplicate, is_recent_duplicate
from bot.gemini_client import (
    CATEGORIES,
    analyze_batch,
    group_same_events,
    safe_int,
)
from bot.models import NewsItem
from bot.publisher import format_post, send_telegram_message
from bot.sources import fetch_all
from bot.state_store import (
    add_recent_published,
    get_gemini_calls_today,
    increment_gemini_calls,
    load_state,
    prune_processed,
    prune_recent_published,
    save_state,
)
from bot.utils import utc_now


def _display_title(item: NewsItem) -> str:
    return item.title_fa if item.title_fa else item.title


def main() -> None:
    config = load_config()
    validate_secrets(config)

    state = load_state()
    prune_processed(state)
    prune_recent_published(state)

    similarity_threshold = float(
        config.get("thresholds", {}).get("similarity_threshold", 0.82)
    )
    max_age_hours = int(config.get("limits", {}).get("max_age_hours", 6))
    max_items_per_run = int(config.get("limits", {}).get("max_items_per_run", 40))
    threshold_default = int(config["thresholds"]["min_importance"])
    threshold_single = int(config["thresholds"]["min_importance_single_source"])

    print("[INFO] Fetching sources...")
    all_items = fetch_all(config)
    print(f"[INFO] Fetched {len(all_items)} raw items.")

    # Age filter (UTC)
    age_cutoff = utc_now() - timedelta(hours=max_age_hours)
    all_items = [item for item in all_items if item.published >= age_cutoff]
    print(f"[INFO] After age filter (> {max_age_hours}h): {len(all_items)} items.")

    # Within-run deduplication
    merged_items = deduplicate(all_items, similarity_threshold)
    print(f"[INFO] After deduplication: {len(merged_items)} items.")

    # Skip URLs already processed in a previous run
    processed_urls = set(state.get("processed", {}).keys())
    new_items = [
        item
        for item in merged_items
        if not any(source.url in processed_urls for source in item.sources)
    ]
    print(f"[INFO] New items after processed-URL filter: {len(new_items)}")

    # Cross-run duplicate check BEFORE analysis (title only)
    recent = state["recent_published"]
    pre_dup_dropped: list[NewsItem] = []
    to_analyze: list[NewsItem] = []
    for item in new_items:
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
    final_to_publish: list[NewsItem] = []
    for item in analyzed:
        if is_recent_duplicate(item.title, item.title_fa, recent, similarity_threshold):
            post_dup_dropped.append(item)
        else:
            final_to_publish.append(item)
    if post_dup_dropped:
        print(
            f"[INFO] Dropped {len(post_dup_dropped)} item(s) as recent duplicates "
            f"(post-analysis)."
        )

    # Split into items that pass the posting threshold vs. those that do not
    passing: list[NewsItem] = []
    failing: list[NewsItem] = []
    for item in final_to_publish:
        t = (
            threshold_single
            if item.is_single_source_telegram()
            else threshold_default
        )
        if item.importance >= t:
            passing.append(item)
        else:
            failing.append(item)

    # One extra Gemini call: merge same-event candidates BEFORE max_posts_per_run
    surviving, grouped_dropped = group_candidates(passing, config, state)

    # Publish: surviving (passed threshold, possibly merged) + failing (will be skipped)
    publish_input = surviving + failing
    published_items, skipped_items, deferred_items, failed_items = publish_items(
        publish_input, config
    )

    # Mark handled URLs as processed
    now_iso = utc_now().isoformat()
    for item in (
        published_items
        + skipped_items
        + pre_dup_dropped
        + post_dup_dropped
        + grouped_dropped
    ):
        for source in item.sources:
            state["processed"][source.url] = now_iso

    # Record published items for cross-run dedupe
    for item in published_items:
        add_recent_published(state, item.title, item.title_fa)

    # last_run is informational only; not used for filtering.
    state["last_run"] = now_iso

    prune_processed(state)
    prune_recent_published(state)

    if config["dry_run"]:
        print("[INFO] DRY_RUN=1: state.json was NOT saved.")
    else:
        save_state(state)
        print("[INFO] state.json saved.")

    print(
        f"[SUMMARY] published={len(published_items)} skipped={len(skipped_items)} "
        f"pre_dup={len(pre_dup_dropped)} post_dup={len(post_dup_dropped)} "
        f"grouped_dropped={len(grouped_dropped)} deferred={len(deferred_items)} "
        f"failed={len(failed_items)}"
    )


def analyze_items(items: list[NewsItem], config: dict, state: dict) -> list[NewsItem]:
    batch_size = int(config["gemini"]["batch_size"])
    max_calls = int(config["gemini"]["max_calls_per_day"])
    model = config["gemini"]["model"]
    api_key = config["gemini_api_key"]
    seconds_between_calls = int(config["gemini"].get("seconds_between_calls", 6))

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

        data = analyze_batch(batch, api_key, model)
        increment_gemini_calls(state, 1)

        if data is None:
            print("[WARN] Gemini batch failed; items will be retried next run.")
        else:
            results.extend(data)

        is_last = idx == len(batch_starts) - 1
        if not is_last:
            print(f"[INFO] Waiting {seconds_between_calls}s before next batch.")
            time.sleep(seconds_between_calls)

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

        # Only require title_fa and summary_fa when importance > 0.
        # Importance 0 items are accepted as analyzed and will be skipped by
        # the publisher and marked processed, so they are never retried.
        if importance > 0 and (not title_fa or not summary_fa):
            continue

        item.importance = importance
        category = str(result.get("category", "world")).lower()
        item.category = category if category in CATEGORIES else "world"
        item.title_fa = title_fa
        item.summary_fa = summary_fa

        analyzed.append(item)

    return analyzed


def group_candidates(
    items: list[NewsItem], config: dict, state: dict
) -> tuple[list[NewsItem], list[NewsItem]]:
    """
    One extra Gemini call that groups same-event candidates.
    Returns (surviving, dropped). Merges sources from dropped items into the
    survivor with the highest importance (tie: more sources). Never crashes.
    """
    if len(items) < 2:
        return items, []

    max_calls = int(config["gemini"]["max_calls_per_day"])
    used_today = get_gemini_calls_today(state)
    if used_today >= max_calls:
        print("[WARN] Gemini daily call cap reached; skipping grouping call.")
        return items, []

    model = config["gemini"]["model"]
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

    # Union-find to handle overlapping groups safely.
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
            dropped.append(other)

        surviving.append(best)

    if dropped:
        print(f"[INFO] Grouping merged {len(dropped)} duplicate item(s).")

    return surviving, dropped


def publish_items(items: list[NewsItem], config: dict):
    threshold_default = int(config["thresholds"]["min_importance"])
    threshold_single = int(config["thresholds"]["min_importance_single_source"])
    max_posts = int(config["limits"]["max_posts_per_run"])
    seconds_between_posts = int(config["limits"].get("seconds_between_posts", 3))

    published_items: list[NewsItem] = []
    skipped_items: list[NewsItem] = []
    deferred_items: list[NewsItem] = []
    failed_items: list[NewsItem] = []

    sorted_items = sorted(
        items,
        key=lambda item: (item.importance, item.published),
        reverse=True,
    )

    posted = 0
    last_posted_at = 0.0

    for item in sorted_items:
        threshold = (
            threshold_single if item.is_single_source_telegram() else threshold_default
        )

        if item.importance < threshold:
            print(
                f"[INFO] Skipped low importance ({item.importance}): "
                f"{_display_title(item)[:80]}"
            )
            skipped_items.append(item)
            continue

        if posted >= max_posts:
            deferred_items.append(item)
            continue

        message = format_post(item)

        if config["dry_run"]:
            print("\n" + "=" * 60)
            print("[DRY RUN] Would send:")
            print(message)
            published_items.append(item)
            posted += 1
            last_posted_at = time.time()
            continue

        if last_posted_at:
            elapsed = time.time() - last_posted_at
            if elapsed < seconds_between_posts:
                time.sleep(seconds_between_posts - elapsed)

        ok = send_telegram_message(
            config["telegram_bot_token"],
            config["telegram_channel_id"],
            message,
        )

        if ok:
            published_items.append(item)
            posted += 1
            last_posted_at = time.time()
            print(f"[INFO] Posted: {_display_title(item)[:80]}")
        else:
            failed_items.append(item)
            print(f"[ERROR] Failed to post: {_display_title(item)[:80]}")

    if deferred_items:
        print(
            f"[INFO] Post limit reached ({max_posts}); "
            f"deferred {len(deferred_items)} item(s)."
        )

    return published_items, skipped_items, deferred_items, failed_items


if __name__ == "__main__":
    main()
