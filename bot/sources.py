"""Fetch news from RSS/Atom feeds and public Telegram previews, and find images."""
import calendar
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import feedparser
import requests
from bs4 import BeautifulSoup

from .models import Item
from .utils import (BROWSER_HEADERS, clean_spaces, download, from_iso, host_of, is_host, is_telegram_link,
                    is_web_url, is_youtube, log, strip_html, to_iso)

EPOCH = "1970-01-01T00:00:00+00:00"


def matches_keywords(text, keywords):
    """True if any keyword starts a word in the text (so 'robot' also matches 'robotics')."""
    text = text.lower()
    return any(re.search(r"(?<![a-z0-9])" + re.escape(str(k).lower()), text) for k in keywords)


def _entry_time(entry):
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        value = entry.get(key)
        if value:
            try:
                return to_iso(datetime.fromtimestamp(calendar.timegm(value), timezone.utc))
            except (ValueError, OverflowError, OSError, TypeError):
                pass
    return ""


def _feed_image(entry, base_url):
    candidates = []
    for key in ("media_content", "media_thumbnail"):
        for media in entry.get(key) or []:
            kind = (media.get("type") or "") + (media.get("medium") or "")
            if not kind or "image" in kind:
                candidates.append(media.get("url"))
    for link in (entry.get("enclosures") or []) + (entry.get("links") or []):
        if str(link.get("type", "")).startswith("image/"):
            candidates.append(link.get("href") or link.get("url"))
    blocks = [entry.get("summary", "")] + [c.get("value", "") for c in entry.get("content") or []]
    for block in blocks:
        match = re.search(r"<img[^>]+src=[\"']([^\"']+)[\"']", block or "", re.I)
        if match:
            candidates.append(match.group(1))
            break
    for candidate in candidates:
        if candidate:
            return urljoin(base_url, candidate.strip())
    return ""


def _make_item(source, url, title, summary, published, image, link):
    record = {"name": source["name"], "tier": source["tier"],
              "type": "telegram" if source.get("type") == "telegram" else "feed",
              "url": link, "post_url": url}
    return Item(url=url, title=title[:300], summary=summary[:600], published=published,
                source_name=source["name"], tier=source["tier"],
                topic_hint=str(source.get("topic_hint", "")), image_url=image, sources=[record])


def parse_feed(source, content, content_type=""):
    """Turn feed bytes into items. Returns (items, number_of_entries_in_feed)."""
    headers = {"content-location": source["url"]}
    if "xml" in content_type:
        headers["content-type"] = content_type
    feed = feedparser.parse(content, response_headers=headers)
    items = []
    for entry in feed.entries:
        try:
            link = urljoin(source["url"], (entry.get("link") or "").strip())
            title = strip_html(entry.get("title"))
            if not title or not is_web_url(link) or link == source["url"]:
                continue
            if source.get("strip_publisher_suffix"):
                title = re.sub(r"\s+[-|–—]\s+[^-|–—]{1,40}$", "", title)
                if len(title.split()) < 4:
                    continue
            if link.startswith("https://github.com/") and "/releases/" in link:
                title = "%s: %s" % (source["name"], title)
            image = "" if source.get("use_feed_image") is False else _feed_image(entry, link)
            items.append(_make_item(source, link, title, strip_html(entry.get("summary")),
                                    _entry_time(entry), image, link))
        except Exception as error:  # one broken entry must not lose the whole feed
            log("Skipped a broken entry in %s: %s" % (source["name"], type(error).__name__))
    return items, len(feed.entries)


def parse_telegram(source, content):
    """Read the public https://t.me/s/<name> preview. Returns (items, messages_seen)."""
    soup = BeautifulSoup(content, "html.parser")
    messages = soup.select("div.tgme_widget_message[data-post]")
    items = []
    for message in messages:
        text_box = message.select_one("div.tgme_widget_message_text.js-message_text") \
            or message.select_one("div.tgme_widget_message_bubble > div.tgme_widget_message_text")
        if text_box is None:
            continue
        for br in text_box.find_all("br"):
            br.replace_with("\n")
        raw = text_box.get_text()
        lines = [clean_spaces(line) for line in raw.split("\n") if clean_spaces(line)]
        if not lines:
            continue
        external = ""
        for anchor in text_box.find_all("a", href=True):
            href = anchor["href"].strip()
            if href.startswith("https://") and is_web_url(href) and not is_telegram_link(href):
                external = href
                break
        stamp = message.select_one("a.tgme_widget_message_date time[datetime]")
        moment = from_iso(stamp["datetime"]) if stamp else None
        post_url = "https://t.me/" + message["data-post"]
        items.append(_make_item(source, post_url, lines[0][:200], clean_spaces(raw),
                                to_iso(moment), "", external))
    return items, len(messages)


def limit_items(source, items):
    """Keyword filter first, then keep only the newest N."""
    keywords = source.get("keyword_filter")
    if keywords:
        items = [i for i in items if matches_keywords(i.title + " " + i.summary, keywords)]
    items = sorted(items, key=lambda i: i.published or EPOCH, reverse=True)
    return items[: source.get("max_items_per_run", 6)]


def fetch_source(source, timeout):
    """Returns (items, ok). Never raises."""
    try:
        status, content, headers, _ = download(source["url"], timeout=timeout)
        if status >= 400:
            log("Source failed: %s (HTTP %s)" % (source["name"], status))
            return [], False
        if source.get("type") == "telegram":
            items, seen = parse_telegram(source, content)
        else:
            items, seen = parse_feed(source, content, headers.get("content-type", ""))
        if seen == 0 and not source.get("allow_empty"):
            log("Source failed: %s (no entries found)" % source["name"])
            return [], False
        return limit_items(source, items), True
    except Exception as error:
        log("Source failed: %s (%s)" % (source["name"], type(error).__name__))
        return [], False


def fetch_all(cfg):
    """Fetch every source in parallel. Returns (items, {source name: success})."""
    timeout = cfg["limits"]["fetch_timeout_seconds"]
    sources = cfg["sources"]
    with ThreadPoolExecutor(max_workers=max(1, int(cfg["limits"]["fetch_workers"]))) as pool:
        results = list(pool.map(lambda s: fetch_source(s, timeout), sources))
    items, health = [], {}
    for source, (found, ok) in zip(sources, results):
        items += found
        health[source["name"]] = ok
    return items, health


# ---------- images ----------
def is_acceptable_image_url(url):
    """Cheap checks on the address only (no network)."""
    if not is_web_url(url) or not url.startswith("https://"):
        return False
    path = urlsplit(url).path.lower()
    if path.endswith((".svg", ".gif")):
        return False
    for segment in path.split("/"):
        if segment.startswith(("logo", "favicon", "sprite", "avatar")):
            return False
        if {"icon", "icons"} & set(re.split(r"[^a-z0-9]+", segment)):
            return False
    return True


def check_image(url):
    """Address checks plus a HEAD request. Never raises."""
    if not is_acceptable_image_url(url):
        return False
    try:
        response = requests.head(url, headers=BROWSER_HEADERS, timeout=8, allow_redirects=True)
        if response.status_code in (403, 405):
            return True
        if response.status_code >= 400 or not response.url.startswith("https://"):
            return False
        if not response.headers.get("content-type", "").lower().startswith("image/"):
            return False
        if "svg" in response.headers["content-type"] or "gif" in response.headers["content-type"]:
            return False
        length = response.headers.get("content-length", "")
        return not (length.isdigit() and int(length) > 5 * 1024 * 1024)
    except Exception:
        return False


def page_image(url):
    """og:image, then twitter:image, from the article page. Returns "" if none."""
    try:
        status, content, _, final_url = download(url, timeout=10, max_bytes=300_000, deadline=12)
        if status >= 400:
            return ""
        soup = BeautifulSoup(content, "html.parser")
        for name in ("og:image", "twitter:image", "twitter:image:src"):
            tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
            if tag and tag.get("content"):
                return urljoin(final_url, tag["content"].strip())
    except Exception as error:
        log("Image lookup failed: %s" % type(error).__name__)
    return ""


def add_images(items, cfg):
    """Set item.image_url to a validated image or "" (most important items first)."""
    lookups = cfg["media"]["max_page_lookups_per_run"]
    for item in sorted(items, key=lambda i: -i.importance):
        candidate, item.image_url = item.image_url, ""
        if not cfg["media"]["enabled"] or item.importance < cfg["media"]["min_importance_for_media"]:
            continue
        links = [s.get("url", "") for s in item.sources if s.get("url")]
        if links and all(is_youtube(u) for u in links):
            continue
        if candidate and not is_youtube(candidate) and check_image(candidate):
            item.image_url = candidate
            continue
        pages = [u for u in links if not is_youtube(u) and not is_telegram_link(u)
                 and not is_host(u, "news.google.com")]
        if pages and lookups > 0:
            lookups -= 1
            found = page_image(pages[0])
            if found and host_of(found) and check_image(found):
                item.image_url = found
