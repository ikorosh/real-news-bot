"""The data object that travels through the pipeline."""
from dataclasses import asdict, dataclass, field, fields

from .utils import normalize_url

# Order used to decide which item is analyzed first and kept when merging.
TIER_PRIORITY = {"official": 0, "media": 1, "persian": 2, "signal": 3, "world": 4}
TOPICS = ("ai_tech", "iran_internet", "world_major", "other")
CATEGORIES = ("politics", "war", "economy", "technology", "ai", "science", "health", "world")


@dataclass
class Item:
    url: str                      # identity of the item (article link, or Telegram post link)
    title: str
    summary: str = ""
    published: str = ""           # ISO text, UTC
    source_name: str = ""
    tier: str = "media"
    topic_hint: str = ""
    image_url: str = ""
    sources: list = field(default_factory=list)   # {name, tier, type, url, post_url}
    alias_urls: list = field(default_factory=list)
    # filled by Gemini
    importance: int = 0
    topic: str = ""
    category: str = ""
    title_fa: str = ""
    summary_fa: str = ""
    emoji: str = ""
    image_prompt: str = ""         # English scene for the AI image
    # queue bookkeeping
    added_at: str = ""
    queued_at: str = ""
    attempts: int = 0
    photo_sent: bool = False
    reviewed: bool = False         # second Gemini check done
    reply_to: int = 0              # message id of an earlier AUREX post this one updates
    message_id: int = 0            # id of the first Telegram message of this post

    def all_urls(self):
        urls = [self.url] + list(self.alias_urls)
        for source in self.sources:
            urls += [source.get("url", ""), source.get("post_url", "")]
        return {normalize_url(u) for u in urls if u}

    def tier_rank(self):
        return min([TIER_PRIORITY.get(s.get("tier"), 9) for s in self.sources]
                   or [TIER_PRIORITY.get(self.tier, 9)])

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        """Build an Item from saved data, ignoring unknown or wrongly typed keys."""
        if not isinstance(data, dict):
            return None
        values = {}
        for f in fields(cls):
            value = data.get(f.name)
            expected = {"str": str, "int": int, "list": list, "bool": bool}[
                f.type if isinstance(f.type, str) else f.type.__name__]
            if isinstance(value, expected):
                values[f.name] = value
        values.setdefault("url", "")
        values.setdefault("title", "")
        item = cls(**values)
        item.sources = [s for s in item.sources if isinstance(s, dict)
                        and all(isinstance(s.get(k, ""), str) for k in ("name", "tier", "type", "url", "post_url"))]
        item.alias_urls = [u for u in item.alias_urls if isinstance(u, str)]
        return item
