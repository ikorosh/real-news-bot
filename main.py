"""AUREX entry point. One run = fetch, analyze, queue, publish at most one post."""
import os
import sys
import time
from datetime import timedelta

from bot import dedupe, edu, image_gen, inbox, publisher, sources, state_store
from bot.config import load_config
from bot.gemini_client import Gemini
from bot.models import Item
from bot.utils import from_iso, log, normalize_url, to_iso

HERE = os.path.dirname(os.path.abspath(__file__))


def select_candidates(items, state, cfg, now):
    """Pipeline steps 2-4: age filter, known URLs, duplicates."""
    threshold = cfg["dedupe"]["similarity_threshold"]
    oldest = now - timedelta(hours=cfg["limits"]["max_age_hours"])
    known = set(state["processed"])
    for queued in state["queue"]:
        known |= queued.all_urls()
    # A real outlet may still confirm a waiting signal-only item that has the very same link.
    waiting = set()
    for held in state["waiting"]:
        if all(s.get("tier") == "signal" for s in held.sources):
            waiting |= held.all_urls()
    fresh, undated = [], 0
    for item in items:
        published = from_iso(item.published)
        if published is None:
            undated += 1
            continue
        links = {normalize_url(u) for u in (item.url, item.sources[0].get("url")) if u}
        if item.tier != "signal":
            links -= waiting
        if published < oldest or links & known:
            continue
        fresh.append(item)
    if undated:
        log("Ignored %d items without a date" % undated)
    result = []
    for item in dedupe.merge_duplicates(fresh, threshold):
        if dedupe.was_recently_published(item, state["recent_published"], threshold):
            state_store.mark_processed(state, item, now)
        else:
            result.append(item)
    return result


def analyze(candidates, state, cfg, gemini, now, started):
    """Step 5-6: ask Gemini in batches and keep what passes the thresholds."""
    limit = cfg["limits"]["max_items_per_run"]
    size = max(1, int(cfg["gemini"]["batch_size"]))
    chosen = candidates[:limit]
    survivors, analyzed = [], 0
    for start in range(0, len(chosen), size):
        if time.monotonic() - started > cfg["limits"]["run_time_budget_seconds"]:
            log("Time budget used up, the rest waits for the next run")
            break
        for item in gemini.analyze(chosen[start:start + size], cfg["emoji_fallback"]):
            analyzed += 1
            state_store.mark_processed(state, item, now)
            minimum = cfg["thresholds"]["per_topic"].get(item.topic)
            if minimum is None or item.importance < minimum:
                continue
            if dedupe.was_recently_published(item, state["recent_published"],
                                             cfg["dedupe"]["similarity_threshold"]):
                continue
            item.added_at = to_iso(now)
            survivors.append(item)
    log("Analyzed %d items, %d passed the thresholds" % (analyzed, len(survivors)))
    return survivors


def group_events(survivors, state, cfg, gemini):
    """Step 7: merge reports of the same event, also against queued and published posts."""
    threshold = cfg["dedupe"]["similarity_threshold"]
    if not survivors:
        return []                      # waiting items keep waiting
    pool = survivors + state["waiting"]
    published = [Item(url="", title=r.get("title", ""), title_fa=r.get("title_fa", ""), topic="published",
                      message_id=r.get("message_id") if isinstance(r.get("message_id"), int) else 0)
                 for r in state["recent_published"][-25:] if r.get("title_fa")]
    context = state["queue"] + published
    everything = pool + context
    groups = []
    for number, item in enumerate(pool, 1):     # cheap local matches first
        for other_number, other in enumerate(everything, 1):
            if other_number > number and dedupe.same_story(item, other, threshold):
                groups.append([number, other_number])
    updates = {}                       # new item index -> message id of the post it updates
    if len(everything) > 1:
        groups += gemini.group(everything)
        if cfg["posting"].get("reply_updates", True):
            for pair in getattr(gemini, "last_updates", []):
                old, new = (str(v).strip() for v in pair)
                if not (old.isdigit() and new.isdigit()):
                    continue
                old, new = int(old) - 1, int(new) - 1
                if (0 <= old < len(everything) and 0 <= new < len(pool)
                        and everything[old].topic == "published" and everything[old].message_id):
                    updates.setdefault(new, everything[old].message_id)
    if updates:   # an update is its own post, so it must not be merged into the post it updates
        update_items = {id(pool[n]) for n in updates}
        groups = [g for g in groups if not (isinstance(g, list) and any(
            str(v).strip().isdigit() and 1 <= int(str(v).strip()) <= len(everything)
            and id(everything[int(str(v).strip()) - 1]) in update_items for v in g))]
        for number, message_id in updates.items():
            pool[number].reply_to = message_id
            log("Update to an earlier post: %s" % pool[number].title[:80])
    state["waiting"] = []
    result = []
    for cluster in dedupe.apply_groups(everything, groups):
        new = [i for i in cluster if any(i is p for p in pool)]
        if not new:
            continue
        if any(i.topic == "published" for i in cluster):
            continue                   # already posted
        queued = [i for i in cluster if any(i is q for q in state["queue"])]
        if queued:
            for item in new:
                dedupe.merge_into(queued[0], item)
            continue
        added = [from_iso(i.added_at) for i in new if from_iso(i.added_at)]
        keeper = dedupe.merge_cluster(new)
        keeper.added_at = to_iso(min(added)) if added else keeper.added_at
        result.append(keeper)
    return result


def enqueue(merged, state, cfg, now):
    """Steps 8-10: confirmation rules, images, queue."""
    threshold = cfg["dedupe"]["similarity_threshold"]
    accepted = []
    for item in merged:
        if not dedupe.is_confirmed(item, cfg["thresholds"]):
            state["waiting"].append(item)
            continue
        existing = next((q for q in state["queue"] + accepted if dedupe.same_story(q, item, threshold)), None)
        if existing:
            dedupe.merge_into(existing, item)
        else:
            accepted.append(item)
    sources.add_images(accepted, cfg)
    for item in accepted:
        item.queued_at = to_iso(now)
        state["queue"].append(item)
    log("Queued %d new items, queue size %d, waiting for confirmation %d"
        % (len(accepted), len(state["queue"]), len(state["waiting"])))


def publish_edu(state, cfg, gemini, telegram, chat_id, dry_run, now, save):
    """Educational post once the daily news limit is reached."""
    if not publisher.edu_due(state, cfg, now):
        return
    item = edu.make_post(state, cfg, gemini, now)
    save()
    if item is None:
        log("No educational post this time")
        return
    if dry_run:
        publisher.print_post(item, cfg, "DRY RUN: educational post")
        return
    item.ai_image = image_gen.generate(item, cfg, state)
    if publisher.publish(telegram, chat_id, item, cfg):
        publisher.record_edu(state, item, cfg, now)
        log("Published educational post: %s" % item.title[:80])
        save()
    else:
        log("Educational post failed")


def publish_step(state, cfg, telegram, chat_id, dry_run, now, save, gemini=None):
    """Step 11."""
    state["queue"], dropped = publisher.clean_queue(state["queue"], cfg, now)
    for item in dropped:
        state_store.mark_processed(state, item, now)
    if dropped:
        log("Dropped %d old or incomplete queue entries" % len(dropped))
    if not cfg["posting"]["enabled"]:
        log("Posting is turned off (posting.enabled: false)")
        return
    item = publisher.pick_next(state, cfg, now)
    if dry_run:
        if item:
            publisher.print_post(item, cfg, "DRY RUN: would publish now")
        else:
            log("DRY RUN: nothing would be published right now (gap, window, limits or empty queue)")
        others = [i for i in state["queue"] if i is not item]
        for other in sorted(others, key=lambda i: -i.importance)[:5]:
            publisher.print_post(other, cfg, "DRY RUN: preview of a queued post")
        return
    if item is None:
        log("Nothing to publish now")
        if gemini is not None:
            publish_edu(state, cfg, gemini, telegram, chat_id, dry_run, now, save)
        return
    while item is not None and gemini is not None and not item.reviewed and item.topic not in ("admin", "edu") \
            and cfg["review"]["enabled"]:
        verdict, reason = gemini.review(item)
        if verdict is None:
            log("Review could not run (%s), publishing the draft" % reason)
            break
        item.reviewed = True
        if verdict != "reject":
            log("Review: %s%s" % (verdict, " (%s)" % reason if reason else ""))
            save()
            break
        log("Review rejected: %s (%s)" % (item.title[:80], reason))
        state["queue"] = [i for i in state["queue"] if i is not item]
        state_store.mark_processed(state, item, now)
        save()
        item = publisher.pick_next(state, cfg, now)
    if item is None:
        log("Nothing left to publish after the review")
        return
    if not item.photo_sent:
        item.ai_image = image_gen.generate(item, cfg, state)
        if item.ai_image:
            log("AI image ready (%d today)" % state["ai_images"]["count"])
    if publisher.publish(telegram, chat_id, item, cfg):
        state["queue"] = [i for i in state["queue"] if i is not item]
        publisher.record_post(state, item, cfg, now)
        state_store.mark_processed(state, item, now)
        log("Published: %s" % item.title[:80])
        save()
    else:
        log("Publishing failed, the post stays in the queue")


def run(cfg, state, gemini, telegram, chat_id, admin_id, dry_run, now, save):
    started = time.monotonic()
    state_store.roll_over_day(state, now)
    state["health"]["first_run_at"] = state["health"]["first_run_at"] or to_iso(now)
    state_store.prune(state, cfg, now)

    last_fetch = from_iso(state["last_fetch_at"])
    if last_fetch and now - last_fetch < timedelta(minutes=cfg["limits"]["fetch_every_minutes"]):
        log("Fetched recently, this run only publishes")
        publish_step(state, cfg, telegram, chat_id, dry_run, now, save, gemini)
        log("Run finished in %.0f seconds" % (time.monotonic() - started))
        return
    state["last_fetch_at"] = to_iso(now)
    items, results = sources.fetch_all(cfg)
    state_store.record_source_health(state, results)
    log("Fetched %d items, %d of %d sources OK" % (len(items), sum(results.values()), len(results)))

    candidates = select_candidates(items, state, cfg, now)
    log("%d new candidates" % len(candidates))
    if candidates or not all(results.values()):
        state["health"]["activity_since_post"] = True
    survivors = analyze(candidates, state, cfg, gemini, now, started)
    enqueue(group_events(survivors, state, cfg, gemini), state, cfg, now)
    publish_step(state, cfg, telegram, chat_id, dry_run, now, save, gemini)

    def send_admin(message):
        if dry_run or not admin_id or telegram is None:
            log("Alert (not sent): " + message)
            return True
        return telegram.call("sendMessage", {"chat_id": admin_id, "text": message}) == "ok"

    state_store.send_alerts(state, cfg, state_store.collect_alerts(state, cfg, gemini, now), send_admin, now)
    log("Run finished in %.0f seconds" % (time.monotonic() - started))


def main():
    from bot.utils import now_utc

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    dry_run = os.environ.get("DRY_RUN", "0").strip().lower() in ("1", "true", "yes")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()
    admin_id = os.environ.get("ADMIN_CHAT_ID", "").strip()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()

    missing = [] if api_key else ["GEMINI_API_KEY"]
    if not dry_run:
        missing += [n for n, v in (("TELEGRAM_BOT_TOKEN", token), ("TELEGRAM_CHANNEL_ID", chat_id)) if not v]
    if missing:
        log("Missing secrets: %s. See README.md." % ", ".join(missing))
        return 1
    try:
        cfg = load_config(os.path.join(HERE, "config.yaml"))
    except Exception as error:
        log("config.yaml cannot be read: %s" % error)
        return 1

    state_path = os.path.join(HERE, "state.json")
    state = state_store.load_state(state_path)

    def save():
        if not dry_run:
            state_store.save_state(state, state_path)

    log("AUREX starting%s, model %s" % (" (DRY RUN)" if dry_run else "", cfg["gemini"]["model"]))
    try:
        gemini = Gemini(api_key, cfg, state["gemini"])
        telegram = None if dry_run else publisher.Telegram(token)
        if not dry_run:
            inbox.process(state, cfg, gemini, token, chat_id, admin_id, now_utc(), save)
        run(cfg, state, gemini, telegram, chat_id, admin_id, dry_run, now_utc(), save)
        return 0
    except Exception as error:
        import traceback

        log("Unexpected error: %s: %s" % (type(error).__name__, error))
        log(traceback.format_exc())
        return 1
    finally:
        save()


if __name__ == "__main__":
    sys.exit(main())
