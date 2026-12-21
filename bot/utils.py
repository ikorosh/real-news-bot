"""Small helper functions used everywhere: logging, time, text and safe downloads."""
import difflib
import html
import os
import re
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
}

SECRET_ENV_NAMES = ("TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN", "ADMIN_CHAT_ID")


def redact(text):
    """Remove secret values from a text before it is printed."""
    text = str(text)
    for name in SECRET_ENV_NAMES:
        value = os.environ.get(name, "").strip()
        if len(value) >= 5:
            text = text.replace(value, "***")
    # Bot API addresses contain the token; hide them even if the variable changed.
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", text)


def log(message):
    line = "%s  %s" % (datetime.now(timezone.utc).strftime("%H:%M:%S"), redact(message))
    try:
        print(line, flush=True)
    except UnicodeEncodeError:  # very old Windows consoles
        print(line.encode("ascii", "replace").decode("ascii"), flush=True)


# ---------- time ----------
def now_utc():
    return datetime.now(timezone.utc)


def to_iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds") if moment else ""


def from_iso(text):
    """Parse an ISO date. Returns None for anything unreadable."""
    if not isinstance(text, str) or not text:
        return None
    try:
        moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# ---------- text ----------
def clean_spaces(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def strip_html(text):
    """Turn a piece of HTML into plain text."""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", str(text or ""))
    text = re.sub(r"<[^>]*>", " ", text)
    return clean_spaces(html.unescape(text))


_LETTERS = str.maketrans("يىك۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "ییک01234567890123456789")


def normalize_title(title):
    """Lowercase, unify Persian/Arabic letters and digits, drop punctuation."""
    text = unicodedata.normalize("NFKC", str(title or "")).translate(_LETTERS).lower()
    text = text.replace("\u200c", " ")
    text = "".join(ch if ch.isalnum() else " " for ch in text)
    return clean_spaces(text)


def similar(first, second, threshold):
    """True when two titles are near-duplicates."""
    a, b = normalize_title(first), normalize_title(second)
    if not a or not b:
        return False
    if a == b:
        return True
    # "GPT-5" and "GPT-6" (or two release numbers) are different news.
    if sorted(re.findall(r"\d+", a)) != sorted(re.findall(r"\d+", b)):
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= threshold


def normalize_url(url):
    """A comparable form of a URL: no tracking parameters, no #fragment."""
    try:
        parts = urlsplit(str(url or "").strip())
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")]
        host = parts.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return urlunsplit(("https", host, parts.path.rstrip("/"), urlencode(query), ""))
    except ValueError:
        return str(url or "")


def host_of(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def is_host(url, *domains):
    host = host_of(url)
    return any(host == d or host.endswith("." + d) for d in domains)


def is_youtube(url):
    return is_host(url, "youtube.com", "youtu.be")


def is_telegram_link(url):
    return is_host(url, "t.me", "telegram.me", "telegram.dog")


def is_web_url(url):
    return isinstance(url, str) and url.startswith(("http://", "https://")) and bool(host_of(url)) \
        and not any(ch.isspace() for ch in url)


# ---------- emoji ----------
_BASE = ("[\U0001F000-\U0001F1E5\U0001F200-\U0001F3FA\U0001F400-\U0001FAFF"
         "\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF]")
_MODIFIER = "\uFE0F?[\U0001F3FB-\U0001F3FF]?[\U000E0020-\U000E007F]*"
EMOJI_RE = re.compile(
    "(?:[\U0001F1E6-\U0001F1FF]{2}|[#*0-9]\uFE0F?\u20E3|"
    + _BASE + _MODIFIER + "(?:\u200D" + _BASE + _MODIFIER + ")*)"
)


def is_single_emoji(text):
    return isinstance(text, str) and EMOJI_RE.fullmatch(text.strip()) is not None


def remove_emojis(text):
    return clean_spaces(EMOJI_RE.sub("", str(text or "")).replace("\uFE0F", ""))


# ---------- network ----------
def download(url, timeout=12, max_bytes=8_000_000, deadline=25):
    """GET a page with a size limit and a total time limit.

    Returns (status_code, body_bytes, headers, final_url). Raises on network errors.
    """
    started = time.monotonic()
    with requests.get(url, headers=BROWSER_HEADERS, timeout=timeout, stream=True) as response:
        chunks, size = [], 0
        for chunk in response.iter_content(16384):
            chunks.append(chunk)
            size += len(chunk)
            if size >= max_bytes or time.monotonic() - started > deadline:
                break
        return response.status_code, b"".join(chunks)[:max_bytes], response.headers, response.url
