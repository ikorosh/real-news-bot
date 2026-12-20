import html
import re
import string
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def parse_feed_datetime(entry: dict) -> datetime | None:
    """Parse RSS/Atom dates from a feedparser entry."""
    for key in ("published_parsed", "updated_parsed"):
        value = entry.get(key)
        if value:
            try:
                return datetime(*value[:6], tzinfo=timezone.utc)
            except Exception:
                pass

    for key in ("published", "updated"):
        value = entry.get(key)
        if value:
            parsed = parse_iso(value)
            if parsed:
                return parsed

    return None


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    soup = BeautifulSoup(text, "html.parser")
    return soup.get_text(" ", strip=True)


def normalize_text(text: str) -> str:
    """Normalize text for near-duplicate comparison."""
    text = (text or "").lower()
    text = re.sub(r"[\u200c\u200e\u200f]", "", text)
    text = re.sub(r"[،؛؟.,:;!?\"'()\[\]{}<>]", " ", text)
    text = text.translate(str.maketrans("", "", string.punctuation))
    text = re.sub(r"\s+", " ", text).strip()
    return text


def truncate(text: str, max_len: int) -> str:
    text = text or ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def escape_html(text: str | None) -> str:
    return html.escape(text or "", quote=True)


def backoff_sleep(attempt: int, base: int = 2) -> None:
    time.sleep(base ** attempt)
