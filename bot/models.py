from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, List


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

    # Filled by the Gemini step.
    importance: int = 0
    category: str = "world"
    title_fa: str = ""
    summary_fa: str = ""

    def is_single_source_telegram(self) -> bool:
        """True when this event appears ONLY in one Telegram channel."""
        return len(self.sources) == 1 and self.sources[0].source_type == "telegram"

    def source_names(self) -> str:
        return ", ".join(source.name for source in self.sources)

    def source_links_html(self, escape_func: Callable[[str], str]) -> str:
        parts = []
        for source in self.sources:
            safe_name = escape_func(source.name)
            safe_url = escape_func(source.url)
            parts.append(f'<a href="{safe_url}">{safe_name}</a>')
        return " | ".join(parts)
