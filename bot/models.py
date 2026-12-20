from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List


@dataclass
class SourceRef:
    name: str
    url: str
    source_type: str  # "rss" or "telegram"
    language: str = "en"


@dataclass
class NewsItem:
    id: str
    title: str
    url: str
    text: str
    published: datetime
    sources: List[SourceRef] = field(default_factory=list)
    category_hint: str = "world"

    # Media (optional).
    image_url: str = ""
    video_url: str = ""

    # Filled by Gemini.
    importance: int = 0
    category: str = "world"
    title_fa: str = ""
    summary_fa: str = ""
    emoji: str = ""

    def is_single_source_telegram(self) -> bool:
        """True when this event appears ONLY in one Telegram channel."""
        return len(self.sources) == 1 and self.sources[0].source_type == "telegram"

    def is_telegram_only(self) -> bool:
        """True when every source for this item is a Telegram channel."""
        return bool(self.sources) and all(
            s.source_type == "telegram" for s in self.sources
        )

    def rss_sources(self) -> List[SourceRef]:
        return [s for s in self.sources if s.source_type == "rss"]

    def source_names(self) -> str:
        return ", ".join(source.name for source in self.sources)

    def source_links_html(self, escape_func: Callable[[str], str]) -> str:
        parts = []
        for source in self.sources:
            safe_name = escape_func(source.name)
            safe_url = escape_func(source.url)
            parts.append(f'<a href="{safe_url}">{safe_name}</a>')
        return " | ".join(parts)

    def first_rss_source(self) -> SourceRef | None:
        for source in self.sources:
            if source.source_type == "rss":
                return source
        return None

    def to_queue_dict(self) -> Dict:
        """Serialize the fields needed to publish later."""
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "title_fa": self.title_fa,
            "summary_fa": self.summary_fa,
            "emoji": self.emoji,
            "category": self.category,
            "importance": self.importance,
            "image_url": self.image_url,
            "video_url": self.video_url,
            "sources": [
                {
                    "name": s.name,
                    "url": s.url,
                    "source_type": s.source_type,
                    "language": s.language,
                }
                for s in self.sources
            ],
            "published": self.published.isoformat() if self.published else None,
        }
