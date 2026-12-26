"""Post formatting, posting rhythm, and sending to Telegram."""
import html
import json
import random
import re
import time
from datetime import timedelta

import requests

from .utils import (from_iso, is_telegram_link, is_web_url, is_youtube, log, now_utc, to_iso)

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
# Which source link to show: official, media, persian, world, then others.
LINK_RANK = {"official": 0, "media": 1, "persian": 2, "world": 3, "signal": 4}

TOPIC_WORDS = (
    ("#رباتیک", r"robot|humanoid|ربات(?!\s*تلگرام)", "🦾"),
    ("#خودرو", r"\bevs?\b|electric vehicle|\btesla\b|self.driving|\bcars?\b|خودرو", "🚗"),
    ("#سخت_افزار", r"\bchips?\b|\bgpus?\b|\bcpus?\b|processor|semiconductor|تراشه|پردازنده", ""),
)


# ---------- formatting ----------
def source_link(item):
    """The best article link to show, or "" (Telegram links are never shown)."""
    ordered = sorted(item.sources, key=lambda s: (
        LINK_RANK.get(s.get("tier"), 9), s.get("type") == "telegram",
        "news.google.com" in s.get("url", "")))
    for source in ordered:
        url = source.get("url", "")
        if is_web_url(url) and not is_telegram_link(url):
            return url
    return ""


def hashtags(item, cfg):
    text = (item.title + " " + item.title_fa).lower()
    if item.topic == "iran_internet":
        tags = ["#اینترنت_ایران"]
    elif item.topic == "world_major":
        tags = ["#جهان"]
    else:
        main = "#هوش_مصنوعی" if item.category == "ai" else "#فناوری"
        for tag, pattern, emoji in TOPIC_WORDS:
            if (emoji and item.emoji == emoji) or re.search(pattern, text):
                main = tag
                break
        tags = [main]
        if item.category == "ai" and main != "#هوش_مصنوعی":
            tags.append("#هوش_مصنوعی")
    for company in cfg["publishing"]["company_hashtags"]:
        company = str(company)
        if re.search(r"(?<![a-z0-9])" + re.escape(company.lower()) + r"(?![a-z0-9])", text):
            tags.append("#" + re.sub(r"\W", "", company))
            break
    return " ".join(tags[:3])


def visible_length(text):
    """Length as Telegram counts it: without tags, in UTF-16 units."""
    plain = html.unescape(re.sub(r"<[^>]+>", "", text))
    return len(plain.encode("utf-16-le")) // 2


def _escape(text):
    return html.escape(text, quote=False)


def footer(item, cfg):
    """Source as a short linked word (no visible URL), then the channel line."""
    lines = []
    link = source_link(item)
    pub = cfg["publishing"]
    label = str(pub.get("source_label", "")).strip()
    source_mark = str(pub.get("source_emoji", "")).strip()
    sign_mark = str(pub.get("signature_emoji", "")).strip()
    if link and label:
        lines.append((source_mark + " " if source_mark else "")
                     + '<a href="%s">%s</a>' % (html.escape(link, quote=True), _escape(label)))
    lines.append((sign_mark + " " if sign_mark else "") + _escape(pub["signature"].strip("\n")))
    return "\n".join(lines)


def headline(item, cfg):
    """Bold headline, with the item's one serious emoji in front when enabled."""
    mark = item.emoji.strip() if cfg["publishing"].get("headline_emoji") and item.emoji else ""
    label = str(cfg["publishing"].get("update_label", "")).strip() if item.reply_to else ""
    title = (label + " | " if label else "") + item.title_fa
    return (mark + " " if mark else "") + "<b>%s</b>" % _escape(title)


def build_post(item, cfg):
    """The complete post in Telegram HTML."""
    from .gemini_client import drop_caveats
    summary = drop_caveats(item.summary_fa, keep_unreleased=item.topic != "edu")   # also cleans queued posts
    while True:
        parts = [headline(item, cfg), _escape(summary)]
        parts.append(footer(item, cfg))
        text = "\n\n".join(p for p in parts if p)
        excess = visible_length(text) - MESSAGE_LIMIT
        if excess <= 0 or not summary:
            return text
        summary = summary[: max(0, len(summary) - excess - 20)].rstrip() + "…"


def plan_messages(item, cfg):
    """List of Bot API calls (method, payload without chat_id) for one item."""
    text = build_post(item, cfg)
    link = source_link(item)
    youtube = is_youtube(link)
    preview = youtube and cfg["publishing"]["link_preview"]
    message = ("sendMessage", {"text": text, "parse_mode": "HTML",
                               "disable_web_page_preview": "false" if preview else "true"})
    photo = getattr(item, "ai_image", None)
    if not photo:
        use_source = (cfg["media"]["enabled"] and item.image_url and not youtube
                      and item.importance >= cfg["media"]["min_importance_for_media"])
        photo = item.image_url if use_source else None
    if not photo:
        plan = [message]
    elif visible_length(text) <= CAPTION_LIMIT:
        plan = [("sendPhoto", {"photo": photo, "caption": text, "parse_mode": "HTML"})]
    else:
        short = "%s\n\n%s" % (headline(item, cfg), footer(item, cfg))
        plan = [("sendPhoto", {"photo": photo, "caption": short, "parse_mode": "HTML"}), message]
    if item.reply_to:   # an update: reply to the earlier post (still posts if that one was deleted)
        method, payload = plan[0]
        plan[0] = (method, dict(payload, reply_parameters=json.dumps(
            {"message_id": item.reply_to, "allow_sending_without_reply": True})))
    return plan


# ---------- rhythm ----------
def in_window(moment, cfg):
    start, end = cfg["posting"]["window_utc_start"], cfg["posting"]["window_utc_end"]
    hour = moment.hour + moment.minute / 60
    if start <= end:
        return start <= hour < end
    return hour >= start or hour < end     # window that crosses midnight


def slot_times(cfg, now):
    """Today's fixed posting times as UTC datetimes (config gives them in local time)."""
    offset = timedelta(minutes=int(cfg["posting"].get("schedule_utc_offset_minutes", 210)))
    local_day = (now + offset).replace(hour=0, minute=0, second=0, microsecond=0)
    slots = []
    for text in cfg["posting"].get("schedule", []) or []:
        match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text))
        if match and int(match.group(1)) < 24 and int(match.group(2)) < 60:
            slots.append(local_day + timedelta(hours=int(match.group(1)), minutes=int(match.group(2))) - offset)
    return sorted(slots)


def slot_open(state, cfg, now):
    """True when the latest fixed time has passed and nothing was posted since it.
    A slot with no good news stays open only until the next slot starts."""
    passed = [s for s in slot_times(cfg, now) if s <= now]
    if not passed:
        return False
    last = from_iso(state["last_post_at"])
    return last is None or last < passed[-1]


def gap_passed(state, now):
    last = from_iso(state["last_post_at"])
    return last is None or now - last >= timedelta(minutes=state["next_gap_minutes"])


def clean_queue(queue, cfg, now):
    """Split the queue into (keep, drop): too old or incomplete entries are dropped."""
    keep, drop = [], []
    max_age = timedelta(hours=cfg["posting"]["queue_max_age_hours"])
    for item in queue:
        queued = from_iso(item.queued_at)
        published = from_iso(item.published)
        too_old = (item.topic not in ("admin", "edu") and published is not None
                   and now - published > timedelta(hours=cfg["limits"].get("max_news_age_hours", 72)))
        bad = (queued is None or now - queued > max_age or too_old or item.topic in ("", "other")
               or item.topic not in cfg["thresholds"]["per_topic"]
               or not item.title_fa.strip() or not item.summary_fa.strip() or item.attempts >= 3)
        (drop if bad else keep).append(item)
    return keep, drop


def pick_next(state, cfg, now):
    """Return the one item to publish now, or None."""
    posting, posted = cfg["posting"], state["posted"]
    if posted["total"] >= posting["max_per_day"]:
        return None
    ordered = sorted(state["queue"], key=lambda i: (
        -i.importance, 0 if i.tier_rank() == 0 else 1, i.queued_at))
    if posting.get("schedule"):
        timing_ok = slot_open(state, cfg, now)
    else:
        timing_ok = in_window(now, cfg) and gap_passed(state, now)
    normal_ok = timing_ok and posted["total"] < posting["target_per_day"]
    for item in ordered:
        cap = posting["topic_daily_caps"].get(item.topic)
        if cap is not None and posted["topics"].get(item.topic, 0) >= cap:
            continue
        if item.importance >= cfg["thresholds"]["breaking_threshold"] or normal_ok:
            return item
    return None


def record_post(state, item, cfg, now):
    posted = state["posted"]
    posted["total"] += 1
    posted["topics"][item.topic] = posted["topics"].get(item.topic, 0) + 1
    low, high = sorted((int(cfg["posting"]["min_gap_minutes"]), int(cfg["posting"]["max_gap_minutes"])))
    state["last_post_at"] = to_iso(now)
    state["next_gap_minutes"] = random.randint(low, high)
    state["recent_published"].append(published_record(item, now))
    state["health"]["activity_since_post"] = False


def published_record(item, now):
    """What is remembered about a published post (the message id lets later updates reply to it)."""
    record = {"title": item.title, "title_fa": item.title_fa, "at": to_iso(now)}
    if item.message_id:
        record["message_id"] = item.message_id
    return record


def edu_due(state, cfg, now):
    """An educational post may go out: news limit reached, edu limit not, window and gap OK."""
    edu, posted = cfg["edu"], state["posted"]
    return (edu["enabled"] and posted["total"] >= cfg["posting"]["max_per_day"]
            and posted.get("edu", 0) < edu["max_per_day"] and in_window(now, cfg) and gap_passed(state, now))


def record_edu(state, item, cfg, now):
    state["posted"]["edu"] = state["posted"].get("edu", 0) + 1
    low, high = sorted((int(cfg["posting"]["min_gap_minutes"]), int(cfg["posting"]["max_gap_minutes"])))
    state["last_post_at"] = to_iso(now)
    state["next_gap_minutes"] = random.randint(low, high)
    state["recent_published"].append(published_record(item, now))
    state["health"]["activity_since_post"] = False


# ---------- Telegram ----------
class Telegram:
    def __init__(self, token, sleep=time.sleep):
        self.base = "https://api.telegram.org/bot%s/" % token
        self.sleep = sleep
        self.last_result = None
        self.last_error = ""

    def call(self, method, payload):
        """Returns "ok", "retry" (try next run), "bad" (this message is rejected)
        or "unknown" (the answer was lost; Telegram may have posted it)."""
        for attempt in range(3):
            try:
                data, files = dict(payload), None
                if isinstance(data.get("photo"), bytes):   # an uploaded AI image
                    files = {"photo": ("aurex.jpg", data.pop("photo"), "image/jpeg")}
                response = requests.post(self.base + method, data=data, files=files, timeout=(10, 60))
            except requests.exceptions.ConnectionError as error:
                log("Telegram %s: network error (%s)" % (method, type(error).__name__))
                if attempt < 2:
                    self.sleep(2 * (attempt + 1))
                continue
            except requests.exceptions.Timeout:
                log("Telegram %s: no answer in time" % method)
                return "unknown"
            except requests.RequestException as error:
                log("Telegram %s failed (%s)" % (method, type(error).__name__))
                return "retry"
            try:
                body = response.json()
                body = body if isinstance(body, dict) else {}
            except ValueError:
                body = {}
            if response.status_code == 200 and body.get("ok"):
                self.last_result = body.get("result")
                return "ok"
            description = str(body.get("description", ""))[:200]
            self.last_error = description
            log("Telegram %s: HTTP %s %s" % (method, response.status_code, description))
            if response.status_code == 429:
                params = body.get("parameters")
                wait = params.get("retry_after", 5) if isinstance(params, dict) else 5
                if isinstance(wait, int) and wait <= 30 and attempt < 2:
                    self.sleep(wait + 1)
                    continue
                return "retry"
            # Setup problems must not throw posts away.
            setup = any(w in description.lower() for w in ("chat not found", "rights", "forbidden", "administrator"))
            if response.status_code == 400 and not setup:
                return "bad"
            return "retry"
        return "retry"


def publish(telegram, chat_id, item, cfg):
    """Send one item. Returns True when it counts as published."""
    plan = plan_messages(item, cfg)
    if item.photo_sent and len(plan) == 2:
        plan = plan[1:]   # the photo already went out on an earlier run
    for index, (method, payload) in enumerate(plan):
        telegram.last_result = None
        result = telegram.call(method, dict(payload, chat_id=chat_id))
        sent = telegram.last_result
        if index == 0 and result == "ok" and isinstance(sent, dict) and isinstance(sent.get("message_id"), int):
            item.message_id = sent["message_id"]
        if result in ("ok", "unknown"):   # "unknown": do not risk posting twice
            if method == "sendPhoto" and len(plan) == 2:
                item.photo_sent = True
            continue
        if result == "bad" and item.reply_to and "repl" in str(getattr(telegram, "last_error", "")).lower():
            item.reply_to = 0
            return publish(telegram, chat_id, item, cfg)
        if method == "sendPhoto" and result == "bad":
            log("Photo rejected, sending as text")
            item.image_url = ""
            item.ai_image = None
            return publish(telegram, chat_id, item, cfg)
        if result == "bad":
            item.attempts += 1
        return False
    return True


def print_post(item, cfg, label):
    log("----- %s (topic %s, importance %d) -----" % (label, item.topic, item.importance))
    for method, payload in plan_messages(item, cfg):
        photo = payload.get("photo")
        if isinstance(photo, bytes):
            photo = "AI image (%d bytes)" % len(photo)
        print("[%s]" % method + (" photo: " + photo if photo else ""))
        print(payload.get("caption") or payload.get("text"))
        print()
