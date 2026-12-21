"""Offline self-test: no network, no API keys. Run:  python tools/selftest.py"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from bot import dedupe, publisher, state_store  # noqa: E402
from bot.config import load_config  # noqa: E402
from bot.models import Item  # noqa: E402
from bot.sources import is_acceptable_image_url, matches_keywords, parse_telegram  # noqa: E402
from bot.utils import EMOJI_RE, is_single_emoji, similar, to_iso  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = load_config(os.path.join(ROOT, "config.yaml"))
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
FAILED = []


def check(name, condition):
    print(("PASS  " if condition else "FAIL  ") + name)
    if not condition:
        FAILED.append(name)


def source(name, tier, url="", kind="feed"):
    url = url if url or kind == "telegram" else "https://example.com/" + name.replace(" ", "-")
    return {"name": name, "tier": tier, "type": kind, "url": url, "post_url": url or "https://t.me/x/1"}


def item(sources, importance=7, topic="ai_tech", **extra):
    values = dict(url=sources[0]["post_url"], title="OpenAI releases a new model", tier=sources[0]["tier"],
                  sources=sources, importance=importance, topic=topic, category="ai",
                  title_fa="مدل تازه OpenAI منتشر شد", summary_fa="خلاصه خبر. اهمیت آن.", emoji="🤖",
                  queued_at=to_iso(NOW))
    values.update(extra)
    return Item(**values)


def main():
    threshold = CFG["dedupe"]["similarity_threshold"]
    check("similar titles are detected", similar("Google unveils new Gemini model!",
                                                 "Google unveils a new Gemini model", threshold))
    check("different numbers are different news", not similar("OpenAI releases GPT-5", "OpenAI releases GPT-6",
                                                              threshold))
    a = item([source("The Verge", "media", "https://a.com/x?utm_source=1")])
    b = item([source("OpenAI", "official", "https://openai.com/y")])
    merged = dedupe.merge_duplicates([a, b], threshold)
    check("duplicates merge, official kept", len(merged) == 1 and merged[0].tier == "official"
          and len(merged[0].sources) == 2)
    groups = dedupe.apply_groups([a, b, a], [[1, 2], [2, 3], ["bad", 99]])
    check("union-find grouping", len(groups) == 1 and len(groups[0]) == 3)

    rules = CFG["thresholds"]
    hn, arxiv = source("Hacker News", "signal"), source("arXiv AI", "signal")
    telegram = source("Telegram A", "signal", "", "telegram")
    verge = source("The Verge", "media")
    check("media alone is confirmed", dedupe.is_confirmed(item([verge]), rules))
    check("weak signal alone is rejected", not dedupe.is_confirmed(item([hn], 7), rules))
    check("two signals do not confirm each other", not dedupe.is_confirmed(item([hn, arxiv], 7), rules))
    check("strong non-Telegram signal is allowed", dedupe.is_confirmed(item([hn], 8), rules))
    check("Telegram only is rejected", not dedupe.is_confirmed(item([telegram], 10), rules))
    check("Telegram plus media is confirmed", dedupe.is_confirmed(item([telegram, verge]), rules))
    check("iran_internet needs two sources", not dedupe.is_confirmed(item([verge], 9, "iran_internet"), rules)
          and dedupe.is_confirmed(item([verge, source("Zoomit", "persian")], 8, "iran_internet"), rules))
    bbc, aj = source("BBC World", "world"), source("Al Jazeera", "world")
    check("world_major rules", dedupe.is_confirmed(item([bbc, aj], 9, "world_major"), rules)
          and not dedupe.is_confirmed(item([bbc, aj], 8, "world_major"), rules))

    state = state_store.empty_state()
    state["queue"] = [item([verge])]
    check("publishes inside the window", publisher.pick_next(state, CFG, NOW) is not None)
    night = NOW.replace(hour=2)
    check("no normal post outside the window", publisher.pick_next(state, CFG, night) is None)
    state["queue"][0].importance = 9
    check("breaking news posts at night", publisher.pick_next(state, CFG, night) is not None)
    state["queue"][0].importance = 7
    state["last_post_at"], state["next_gap_minutes"] = to_iso(NOW - timedelta(minutes=20)), 60
    check("gap blocks a normal post", publisher.pick_next(state, CFG, NOW) is None)
    check("gap passes later", publisher.pick_next(state, CFG, NOW + timedelta(minutes=41)) is not None)
    state["posted"]["total"] = CFG["posting"]["max_per_day"]
    state["queue"][0].importance = 10
    check("max_per_day is never exceeded", publisher.pick_next(state, CFG, NOW) is None)
    state_store.roll_over_day(state, NOW)
    check("counters reset on a new day", state["posted"]["total"] == 0)
    publisher.record_post(state, state["queue"][0], CFG, NOW)
    check("next gap is random in range", 35 <= state["next_gap_minutes"] <= 110)

    old = item([verge], queued_at=to_iso(NOW - timedelta(hours=13)))
    empty = item([verge], title_fa="")
    other = item([verge], topic="other")
    keep, drop = publisher.clean_queue([item([verge]), old, empty, other], CFG, NOW)
    check("old and incomplete queue entries are dropped", len(keep) == 1 and len(drop) == 3)

    post = publisher.build_post(item([telegram, source("The Verge", "media", "https://v.com/a?x=1&y=2")]), CFG)
    check("only the title has an emoji (besides the source label)",
          len(EMOJI_RE.findall(post.replace(CFG["publishing"]["source_label"], ""))) == 1)
    check("signature is two consecutive lines", post.endswith("\n\n.\n@aurextec"))
    check("no t.me link or Telegram source name", "t.me" not in post and "Telegram A" not in post)
    check("source URL is plain and escaped", "📎Source: https://v.com/a?x=1&amp;y=2" in post and "<a " not in post)
    check("Telegram-only post has no Source line", "Source:" not in publisher.build_post(item([telegram]), CFG))
    long_item = item([verge], summary_fa="متن " * 400, image_url="https://v.com/i.jpg")
    plan = publisher.plan_messages(long_item, CFG)
    check("long caption becomes photo plus message", [m for m, _ in plan] == ["sendPhoto", "sendMessage"]
          and publisher.visible_length(plan[0][1]["caption"]) <= 1024)
    huge = publisher.build_post(item([verge], summary_fa="متن " * 3000), CFG)
    check("message fits 4096", publisher.visible_length(huge) <= 4096)
    video = item([source("OpenAI YouTube", "official", "https://www.youtube.com/watch?v=abc")],
                 image_url="https://v.com/i.jpg")
    method, payload = publisher.plan_messages(video, CFG)[0]
    check("YouTube uses a text post with preview", method == "sendMessage"
          and payload["disable_web_page_preview"] == "false")

    check("silicon image is accepted", is_acceptable_image_url("https://x.com/img/silicon-chip.jpg"))
    for bad in ("https://x.com/logo.svg", "https://x.com/a/favicon.png", "https://x.com/icons/a.png",
                "https://x.com/site-icon.png", "http://x.com/a.jpg", "https://x.com/a.gif"):
        check("image rejected: " + bad, not is_acceptable_image_url(bad))
    check("emoji validation", all(map(is_single_emoji, ["🤖", "⚔️", "🇮🇷", "🛡"]))
          and not any(map(is_single_emoji, ["🤖🚀", "a", "", None])))
    check("keyword filter", matches_keywords("New robotics work", ["robot"])
          and not matches_keywords("Magenta paint", ["agent"]))

    page = ('<div class="tgme_widget_message" data-post="chan/5"><div class="tgme_widget_message_text '
            'js-message_text">New model<br/><a href="https://t.me/other">x</a> '
            '<a href="https://site.com/a">y</a></div><a class="tgme_widget_message_date">'
            '<time datetime="2026-01-10T10:00:00+00:00"></time></a></div>'
            '<div class="tgme_widget_message" data-post="chan/6"></div>')
    found, seen = parse_telegram({"name": "T", "tier": "signal", "type": "telegram"}, page.encode())
    check("Telegram preview parsing", seen == 2 and len(found) == 1
          and found[0].sources[0]["url"] == "https://site.com/a" and found[0].title == "New model")

    import main as pipeline

    memory = state_store.empty_state()
    held = item([hn], published=to_iso(NOW))
    memory["waiting"] = [held]
    state_store.mark_processed(memory, held, NOW)
    again = item([hn], published=to_iso(NOW))
    link = hn["url"]
    confirmer = item([dict(verge, url=link, post_url=link)], published=to_iso(NOW))
    check("a waiting signal item is not analyzed twice",
          pipeline.select_candidates([again], memory, CFG, NOW) == [])
    check("a real outlet with the same link can still confirm it",
          len(pipeline.select_candidates([confirmer], memory, CFG, NOW)) == 1)

    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "state.json")
        for label, content in (("broken", "{<<<<<<< not json"), ("a list", "[1,2]"),
                               ("old", json.dumps({"processed": [], "queue": [5, {"x": 1}],
                                                   "health": None, "unknown": True}))):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
            loaded = state_store.load_state(path)
            check("state loading survives " + label + " file",
                  isinstance(loaded["processed"], dict) and "sources" in loaded["health"])
        saved = state_store.empty_state()
        saved["queue"] = [item([verge])]
        state_store.save_state(saved, path)
        check("state save and load", state_store.load_state(path)["queue"][0].title_fa == saved["queue"][0].title_fa)

    print("\n%s" % ("ALL CHECKS PASSED" if not FAILED else "%d CHECK(S) FAILED" % len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
