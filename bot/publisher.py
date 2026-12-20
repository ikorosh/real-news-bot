import random
import time

import requests

from bot.models import NewsItem, SourceRef
from bot.utils import escape_html

REQUEST_TIMEOUT = 30
TELEGRAM_MSG_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024

CATEGORY_HASHTAG = {
    "politics": "#سیاست",
    "war": "#جنگ",
    "economy": "#اقتصاد",
    "technology": "#فناوری",
    "ai": "#هوش_مصنوعی",
    "science": "#علم",
    "health": "#سلامت",
    "world": "#جهان",
}

DEFAULT_FALLBACK_EMOJI = {
    "politics": "🏛️",
    "war": "⚔️",
    "economy": "💹",
    "technology": "💻",
    "ai": "🤖",
    "science": "🔬",
    "health": "🦠",
    "world": "🌍",
}


def _resolve_emoji(item: NewsItem, fallback_map: dict) -> str:
    """Use the model's emoji if valid, else the category fallback."""
    if item.emoji:
        core = item.emoji.strip()
        if core:
            return core
    return fallback_map.get(item.category, "🌍")


def _build_source_line(item: NewsItem, publishing: dict) -> str:
    """Return the source line or '' when it should be omitted."""
    show_telegram = bool(publishing.get("show_telegram_channel_names", False))

    if show_telegram:
        sources = item.sources
    else:
        sources = item.rss_sources()

    if not sources:
        return ""

    parts = []
    for source in sources:
        safe_name = escape_html(source.name)
        safe_url = escape_html(source.url)
        parts.append(f'<a href="{safe_url}">{safe_name}</a>')

    return "منبع: " + " | ".join(parts)


def build_post_html(item: NewsItem, config: dict) -> str:
    """Build the full HTML post body (no truncation)."""
    publishing = config.get("publishing", {})
    fallback_map = config.get("emoji_fallback", DEFAULT_FALLBACK_EMOJI)

    emoji = _resolve_emoji(item, fallback_map)
    headline = escape_html(item.title_fa)
    summary = escape_html(item.summary_fa)
    hashtag = CATEGORY_HASHTAG.get(item.category, "#جهان")
    signature = (publishing.get("signature", "") or "").strip()
    label_unconfirmed = bool(publishing.get("label_unconfirmed", True))

    parts = []

    if label_unconfirmed and item.is_single_source_telegram():
        parts.append("⚠️ تأییدنشده، تک‌منبع")

    parts.append(f"{emoji} <b>{headline}</b>")
    parts.append(summary)

    source_line = _build_source_line(item, publishing)
    if source_line:
        parts.append(source_line)

    parts.append(hashtag)

    # Signature block: "." on its own line, then the signature directly on the
    # next line (single "\n" between them, no blank line in between).
    if signature:
        parts.append("." + "\n" + signature)

    return "\n\n".join(parts)


def build_short_caption(item: NewsItem, config: dict) -> str:
    """A short caption for media fallback: emoji + bold headline + signature."""
    publishing = config.get("publishing", {})
    fallback_map = config.get("emoji_fallback", DEFAULT_FALLBACK_EMOJI)

    emoji = _resolve_emoji(item, fallback_map)
    headline = escape_html(item.title_fa)
    signature = (publishing.get("signature", "") or "").strip()

    parts = [f"{emoji} <b>{headline}</b>"]
    if signature:
        parts.append("." + "\n" + signature)
    return "\n\n".join(parts)


def should_preview_link(item: NewsItem, publishing: dict) -> bool:
    """Preview only when the first source is an RSS article link, not Google News."""
    if not publishing.get("link_preview_for_rss", True):
        return False
    first = item.first_rss_source()
    if first is None:
        return False
    url = (first.url or "").lower()
    if "news.google.com" in url:
        return False
    return True


def _telegram_call(bot_token: str, method: str, payload: dict, max_retries: int = 3):
    """Call a Telegram Bot API method with backoff. Returns (ok, response_json)."""
    url = f"https://api.telegram.org/bot{bot_token}/{method}"

    for attempt in range(max_retries + 1):
        try:
            response = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)

            if response.status_code == 429:
                retry_after = 5
                try:
                    retry_after = response.json().get("parameters", {}).get(
                        "retry_after", 5
                    )
                except Exception:
                    pass
                print(f"[WARN] Telegram rate limit; waiting {retry_after}s.")
                time.sleep(retry_after + 1)
                continue

            if response.status_code >= 400:
                print(
                    f"[ERROR] Telegram {method} failed: "
                    f"{response.status_code} {response.text[:300]}"
                )
                return False, None

            try:
                return True, response.json()
            except Exception:
                return True, {}

        except requests.RequestException as exc:
            print(f"[WARN] Telegram network error ({method}): {exc}")
            time.sleep(2 ** attempt)

    return False, None


def send_message(bot_token: str, channel_id: str, text: str, preview: bool) -> bool:
    if len(text) > TELEGRAM_MSG_LIMIT:
        text = text[: TELEGRAM_MSG_LIMIT - 1] + "…"

    payload = {
        "chat_id": channel_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": not preview,
    }
    ok, _ = _telegram_call(bot_token, "sendMessage", payload)
    return ok


def send_photo(bot_token: str, channel_id: str, photo_url: str, caption: str, preview: bool) -> bool:
    payload = {
        "chat_id": channel_id,
        "photo": photo_url,
        "caption": caption[:TELEGRAM_CAPTION_LIMIT],
        "parse_mode": "HTML",
    }
    ok, _ = _telegram_call(bot_token, "sendPhoto", payload)
    return ok


def send_video(bot_token: str, channel_id: str, video_url: str, caption: str, preview: bool) -> bool:
    payload = {
        "chat_id": channel_id,
        "video": video_url,
        "caption": caption[:TELEGRAM_CAPTION_LIMIT],
        "parse_mode": "HTML",
        "supports_streaming": True,
    }
    ok, _ = _telegram_call(bot_token, "sendVideo", payload)
    return ok


def publish_item(item: NewsItem, config: dict) -> bool:
    """
    Publish one item, handling media and fallbacks.
    Returns True if the post was delivered (including fallback text).
    """
    bot_token = config["telegram_bot_token"]
    channel_id = config["telegram_channel_id"]
    publishing = config.get("publishing", {})
    media_cfg = config.get("media", {})

    preview = should_preview_link(item, publishing)
    full_html = build_post_html(item, config)

    if config.get("dry_run"):
        print("\n" + "=" * 60)
        print("[DRY RUN] Would send:")
        print(full_html)
        if media_cfg.get("enabled") and item.importance >= int(
            media_cfg.get("min_importance_for_media", 7)
        ):
            if item.video_url:
                print(f"[DRY RUN] media=video url={item.video_url}")
            elif item.image_url:
                print(f"[DRY RUN] media=photo url={item.image_url}")
        return True

    use_media = bool(media_cfg.get("enabled")) and item.importance >= int(
        media_cfg.get("min_importance_for_media", 7)
    )

    if use_media and (item.video_url or item.image_url):
        if len(full_html) <= TELEGRAM_CAPTION_LIMIT:
            caption = full_html
        else:
            caption = build_short_caption(item, config)

        delivered = False

        # Video first.
        if item.video_url:
            if send_video(bot_token, channel_id, item.video_url, caption, preview):
                delivered = True

        # Photo (either as primary or fallback from video).
        if not delivered and item.image_url:
            if send_photo(bot_token, channel_id, item.image_url, caption, preview):
                delivered = True

        # If media posted and the caption was short, we're done.
        if delivered:
            if len(full_html) > TELEGRAM_CAPTION_LIMIT:
                # Media went out with a short caption; send full text now.
                return send_message(bot_token, channel_id, full_html, preview)
            return True

        # Media fell through entirely; fall through to text.

    # Plain text fallback (or no media).
    return send_message(bot_token, channel_id, full_html, preview)


def wait_jitter(posting_cfg: dict) -> None:
    lo = int(posting_cfg.get("jitter_seconds_min", 20))
    hi = int(posting_cfg.get("jitter_seconds_max", 150))
    if hi < lo:
        hi = lo
    delay = random.randint(lo, hi)
    print(f"[INFO] Waiting {delay}s before posting.")
    time.sleep(delay)
