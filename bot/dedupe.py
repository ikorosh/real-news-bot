from difflib import SequenceMatcher
from typing import List

from bot.models import NewsItem
from bot.utils import normalize_text

SIMILARITY_THRESHOLD = 0.82


def deduplicate(
    items: List[NewsItem], threshold: float = SIMILARITY_THRESHOLD
) -> List[NewsItem]:
    """Remove exact URL duplicates and merge near-duplicate titles."""
    merged: List[NewsItem] = []

    for item in items:
        match = None
        for existing in merged:
            if same_event(existing, item, threshold):
                match = existing
                break

        if match is None:
            merged.append(item)
            continue

        existing_urls = {source.url for source in match.sources}
        for source in item.sources:
            if source.url not in existing_urls:
                match.sources.append(source)

        if item.published < match.published:
            match.published = item.published

        if len(item.text) > len(match.text):
            match.text = item.text

        # Media merge: keep survivor's; else prefer video, then photo.
        if not match.video_url and item.video_url:
            match.video_url = item.video_url
        if not match.image_url and item.image_url:
            match.image_url = item.image_url

    return merged


def same_event(
    a: NewsItem, b: NewsItem, threshold: float = SIMILARITY_THRESHOLD
) -> bool:
    if a.url == b.url:
        return True

    title_a = normalize_text(a.title)
    title_b = normalize_text(b.title)

    if not title_a or not title_b:
        return False

    ratio = SequenceMatcher(None, title_a, title_b).ratio()
    return ratio >= threshold


def is_recent_duplicate(
    title: str, title_fa: str, recent_list: list, threshold: float
) -> bool:
    """True if title or title_fa is similar to any stored recent entry."""
    candidates: list = []
    if title:
        candidates.append(normalize_text(title))
    if title_fa:
        candidates.append(normalize_text(title_fa))

    if not candidates:
        return False

    for entry in recent_list:
        stored_values: list = []
        if entry.get("title_norm"):
            stored_values.append(entry["title_norm"])
        if entry.get("title_fa_norm"):
            stored_values.append(entry["title_fa_norm"])

        for candidate in candidates:
            for stored in stored_values:
                if SequenceMatcher(None, candidate, stored).ratio() >= threshold:
                    return True

    return False
