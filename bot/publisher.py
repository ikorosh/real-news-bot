import time

import requests

from bot.models import NewsItem
from bot.utils import escape_html

CATEGORY_EMOJI = {
    "politics": "🏛️",
    "war": "⚔️",
    "tech": "💻",
    "ai": "🤖",
    "science": "🔬",
    "world": "🌍",
    "other": "📰",
}

CATEGORY_HASHTAG = {
    "politics": "#سیاست",
    "war": "#جنگ",
    "tech": "#فناوری",
    "ai": "#هوش_مصنوعی",
    "science": "#علم",
    "world": "#جهان",
    "other": "#اخبار",
}


def format_post(item: NewsItem) -> str:
    emoji = CATEGORY_EMOJI.get(item.category, "📰")
    headline = escape_html(item.title_fa)
    summary = escape_html(item.summary_fa)
    source_links = item.source_links_html(escape_html)
    hashtag = CATEGORY_HASHTAG.get(item.category, "#اخبار")

    parts = []

    if item.is_single_source_telegram():
        parts.append("⚠️ <b>تأییدنشده، تک‌منبع</b>")

    parts.append(f"{emoji} <b>{headline}</b>")
    parts.append(summary)
    parts.append(f"منبع: {source_links}")
    parts.append(hashtag)

    return "\n\n".join(parts)


def send_telegram_message(
    bot_token: str,
    channel_id: str,
    text: str,
    max_retries: int = 3,
) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": channel_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    for attempt in range(max_retries + 1):
        try:
            response = requests.post(url, json=payload, timeout=20)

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
                    f"[ERROR] Telegram send failed: "
                    f"{response.status_code} {response.text[:300]}"
                )
                return False

            return True

        except requests.RequestException as exc:
            print(f"[WARN] Telegram network error: {exc}")
            time.sleep(2 ** attempt)

    return False
