import time
from datetime import timedelta

from bot.config import load_config, validate_secrets
from bot.dedupe import deduplicate, is_recent_duplicate
from bot.gemini_client import CATEGORIES, analyze_batch, safe_int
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

    # Cross-run duplicate check AFTER analysis (now title_fa is available)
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

    # Publish
    published_items, skipped_items, deferred_items, failed_items = publish_items(
        final_to_publish, config
    )

    # Mark handled URLs as processed (published, low-importance, and dedupe-dropped)
    now_iso = utc_now().isoformat()
    for item in (
        published_items + skipped_items + pre_dup_dropped + post_dup_dropped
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
        f"deferred={len(deferred_items)} failed={len(failed_items)}"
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

        title_fa = str(result.get("title_fa", "")).strip()
        summary_fa = str(result.get("summary_fa", "")).strip()

        # Requirement: missing title_fa (or summary) = treat as not analyzed.
        if not title_fa or not summary_fa:
            continue

        item.importance = safe_int(result.get("importance", 0))
        category = str(result.get("category", "world")).lower()
        item.category = category if category in CATEGORIES else "world"
        item.title_fa = title_fa
        item.summary_fa = summary_fa

        analyzed.append(item)

    return analyzed


def publish_items(items: list[NewsItem], config: dict):
    threshold_default = int(config["thresholds"]["min_importance"])
    threshold_single = int(config["thresholds"]["min_importance_single_source"])
    max_posts = int(config["limits"]["max_posts_per_run"])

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

    for item in sorted_items:
        threshold = (
            threshold_single if item.is_single_source_telegram() else threshold_default
        )

        if item.importance < threshold:
            print(
                f"[INFO] Skipped low importance ({item.importance}): "
                f"{item.title[:80]}"
            )
            skipped_items.append(item)
            continue

        if posted >= max_posts:
            print(f"[INFO] Post limit reached ({max_posts}); deferring remaining items.")
            deferred_items.append(item)
            continue

        message = format_post(item)

        if config["dry_run"]:
            print("\n" + "=" * 60)
            print("[DRY RUN] Would send:")
            print(message)
            published_items.append(item)
            posted += 1
            continue

        ok = send_telegram_message(
            config["telegram_bot_token"],
            config["telegram_channel_id"],
            message,
        )

        if ok:
            published_items.append(item)
            posted += 1
            print(f"[INFO] Posted: {item.title[:80]}")
        else:
            failed_items.append(item)
            print(f"[ERROR] Failed to post: {item.title[:80]}")

    return published_items, skipped_items, deferred_items, failed_items


if __name__ == "__main__":
    main()
