from datetime import datetime, timezone
from typing import List

import feedparser
import requests
from bs4 import BeautifulSoup

from bot.models import NewsItem, SourceRef
from bot.utils import parse_feed_datetime, strip_html, truncate

REQUEST_TIMEOUT = 20
USER_AGENT_RSS = "RealNewsBot/1.0 (+https://github.com/)"
USER_AGENT_TELEGRAM = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def fetch_all(config: dict) -> List[NewsItem]:
    items: List[NewsItem] = []

    for source in config.get("sources", {}).get("rss", []):
        try:
            items.extend(fetch_rss(source))
        except Exception as exc:
            print(f"[WARN] RSS source crashed: {exc}")

    for channel in config.get("sources", {}).get("telegram", []):
        try:
            items.extend(fetch_telegram(channel))
        except Exception as exc:
            print(f"[WARN] Telegram source crashed: {exc}")

    return items


def _strip_publisher_suffix(title: str) -> str:
    """Google News titles are 'Headline - Publisher'. Strip the trailing part."""
    if " - " in title:
        return title.rsplit(" - ", 1)[0].strip()
    return title


def fetch_rss(source: dict) -> List[NewsItem]:
    name = source.get("name", "RSS")
    url = source.get("url", "")
    language = source.get("language", "en")
    category_hint = source.get("category_hint", "world")
    strip_publisher = bool(source.get("strip_publisher_suffix", False))

    if not url:
        print(f"[WARN] RSS source '{name}' has no URL; skipping.")
        return []

    try:
        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT_RSS},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        feed = feedparser.parse(response.content)
    except Exception as exc:
        print(f"[WARN] RSS fetch failed for '{name}': {exc}")
        return []

    items: List[NewsItem] = []
    dropped_short = 0

    for entry in feed.entries:
        title = (entry.get("title") or "").strip()
        link = (entry.get("link") or "").strip()

        if not title or not link:
            continue

        if strip_publisher:
            title = _strip_publisher_suffix(title)
            if len(title.split()) < 4:
                dropped_short += 1
                continue

        if not title:
            continue

        published = parse_feed_datetime(entry)
        if published is None:
            continue

        summary = entry.get("summary") or entry.get("description") or ""
        summary = strip_html(summary)[:1200]

        item = NewsItem(
            id=link,
            title=title,
            url=link,
            text=summary,
            published=published,
            sources=[
                SourceRef(
                    name=name,
                    url=link,
                    source_type="rss",
                    language=language,
                )
            ],
            category_hint=category_hint,
        )
        items.append(item)

    if dropped_short:
        print(f"[INFO] RSS '{name}': dropped {dropped_short} short/section title(s)")
    print(f"[INFO] RSS '{name}': {len(items)} items")
    return items


def _extract_media_url(message, channel) -> tuple:
    """Return (image_url, video_url) from a Telegram web message element."""
    image_url = ""
    video_url = ""

    try:
        if channel.get("send_photo"):
            photo = message.select_one(".tgme_widget_message_photo_wrap")
            if photo is not None:
                style = photo.get("style") or ""
                # style looks like: background-image:url('https://...')
                marker = "url('"
                start = style.find(marker)
                if start != -1:
                    start += len(marker)
                    end = style.find("')", start)
                    if end != -1 and end > start:
                        image_url = style[start:end].strip()

        if channel.get("send_video"):
            video_wrap = message.select_one(".tgme_widget_message_video_wrap")
            if video_wrap is not None:
                video = video_wrap.select_one("video")
                if video is not None:
                    src = (video.get("src") or "").strip()
                    if src:
                        video_url = src
    except Exception as exc:
        print(f"[WARN] Media parse error: {exc}")
        return "", ""

    return image_url, video_url


def fetch_telegram(channel: dict) -> List[NewsItem]:
    username = channel.get("username", "").strip()
    name = channel.get("name", username)
    language = channel.get("language", "en")
    category_hint = channel.get("category_hint", "world")

    if not username:
        print(f"[WARN] Telegram channel '{name}' has no username; skipping.")
        return []

    url = f"https://t.me/s/{username}"

    try:
        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT_TELEGRAM},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except Exception as exc:
        print(f"[WARN] Telegram fetch failed for '{username}': {exc}")
        return []

    soup = BeautifulSoup(response.text, "html.parser")
    messages = soup.select("div.tgme_widget_message[data-post]")

    items: List[NewsItem] = []

    for message in messages:
        try:
            data_post = message.get("data-post", "")
            if "/" not in data_post:
                continue

            message_id = data_post.split("/")[-1]

            text_element = message.select_one(".tgme_widget_message_text")
            if text_element is None:
                continue

            text = text_element.get_text("\n", strip=True)
            if not text:
                continue

            time_element = message.select_one("time[datetime]")
            if time_element is None or not time_element.get("datetime"):
                continue

            published = datetime.fromisoformat(
                time_element["datetime"].replace("Z", "+00:00")
            )
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)

            post_url = f"https://t.me/{username}/{message_id}"
            image_url, video_url = _extract_media_url(message, channel)

            item = NewsItem(
                id=f"tg:{username}:{message_id}",
                title=truncate(text.split("\n")[0], 120),
                url=post_url,
                text=text[:1500],
                published=published,
                sources=[
                    SourceRef(
                        name=name,
                        url=post_url,
                        source_type="telegram",
                        language=language,
                    )
                ],
                category_hint=category_hint,
                image_url=image_url,
                video_url=video_url,
            )
            items.append(item)

        except Exception as exc:
            print(f"[WARN] Telegram parse error in '{username}': {exc}")
            continue

    print(f"[INFO] Telegram '{username}': {len(items)} items")
    return items
