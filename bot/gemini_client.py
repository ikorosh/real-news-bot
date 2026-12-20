import json
import time
from typing import List

from google import genai

from bot.models import NewsItem

CATEGORIES = [
    "politics",
    "war",
    "economy",
    "technology",
    "ai",
    "science",
    "health",
    "world",
]


def build_prompt(items: List[NewsItem], fallback_emojis: dict) -> str:
    payload = []
    for item in items:
        payload.append(
            {
                "id": item.id,
                "title": item.title,
                "text": item.text[:1200],
                "sources": [source.name for source in item.sources],
                "language": item.sources[0].language if item.sources else "en",
                "category_hint": item.category_hint,
            }
        )

    emoji_map = json.dumps(fallback_emojis or {}, ensure_ascii=False)

    return f"""
You are a neutral news editor for a Persian-language Telegram channel.

Read the news items below and return ONLY a JSON array. Do not include any text
outside the JSON array. Each element must have exactly these keys:

- "id": same string id as the input item
- "importance": integer from 0 to 10
- "category": one of {CATEGORIES}
- "title_fa": a short, neutral, accurate Persian headline in your own wording.
  Never copy it verbatim from Persian-language sources. Keep every name, number
  and date exact. Required when importance > 0.
- "summary_fa": 2-3 sentences of fluent professional Persian. Required when
  importance > 0.
- "emoji": exactly ONE emoji that fits the news (country flag for
  country-specific news, 🤖 AI, 💻 tech, 🚀 space, 🔬 science, ⚔️ war/military,
  🏛 politics, 🌍 world, 🛡 security, ⚡ energy, 🦠 health, etc.).

Importance rubric:
- 9-10: major world-changing or breaking events (wars, major attacks, big
  political decisions, major disasters, landmark AI/science breakthroughs).
- 7-8: significant developments with broad international impact, or major
  tech/AI/science news.
- 5-6: notable but narrower news.
- 0-4: routine, sports results, entertainment, celebrity, local news, opinion,
  clickbait, ads.

Prefer first reports of new developments with concrete facts and numbers.
Give low scores to repeated coverage of old stories.

Rules:
1. No personal opinion, no speculation, no added facts.
2. Keep every name, number, and date exactly as in the source.
3. If a claim is unverified, mark it as such in Persian (for example "ادعا شده"
   or "گزارش شده").
4. Ignore rumors, clickbait, advertisements, sponsored posts, "subscribe/join"
   posts, bot promotions, giveaways and channel self-promotion. Give them
   importance 0.
5. For Persian-language source posts, never copy sentences verbatim. Rewrite in
   your own wording while keeping every name, number and date exact.
6. If an item is not newsworthy, set importance 0 and leave title_fa and
   summary_fa empty.

If you are unsure about the emoji, use the category fallback map:
{emoji_map}

Input items:
{json.dumps(payload, ensure_ascii=False)}
""".strip()


def build_grouping_prompt(candidates: list) -> str:
    return f"""
You are a news editor. The news items below may describe the SAME specific
real-world event, even if their Persian headlines are worded differently or come
from different sources.

Return ONLY a JSON array of groups. Each group is an object with a single key
"ids": a list of item ids that all describe the same real-world event.

Rules:
1. Only group items that clearly describe the same specific real-world event.
2. Items about different events must be in different groups.
3. Groups must contain 2 or more ids. Do not return singleton groups.
4. Do not include any text outside the JSON array.
5. Use the exact ids provided in the input.
6. Every id may appear in at most one group.

Input items:
{json.dumps(candidates, ensure_ascii=False)}
""".strip()


def _is_rate_limit_error(exc: Exception) -> bool:
    if "429" in str(exc):
        return True
    if getattr(exc, "status_code", None) == 429:
        return True
    if getattr(exc, "code", None) == 429:
        return True
    return False


def _call_gemini_for_json(api_key: str, model: str, prompt: str):
    """One Gemini JSON call with safe parsing. Returns a list or None."""
    try:
        client = genai.Client(api_key=api_key)
    except Exception as exc:
        print(f"[WARN] Gemini client init failed: {exc}")
        return None

    for attempt in range(2):
        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config={"temperature": 0.2},
            )
            text = getattr(response, "text", None)
            if not text:
                print("[WARN] Gemini returned an empty response.")
                if attempt == 0:
                    time.sleep(2)
                continue

            data = parse_json_array(text)
            if data is not None:
                return data

            print("[WARN] Gemini returned malformed JSON; retrying once.")
            if attempt == 0:
                time.sleep(2)

        except Exception as exc:
            print(f"[WARN] Gemini request failed: {exc}")
            if attempt == 0:
                if _is_rate_limit_error(exc):
                    print("[WARN] Gemini 429; waiting 30s before retry.")
                    time.sleep(30)
                else:
                    time.sleep(2)

    return None


def analyze_batch(
    items: List[NewsItem], api_key: str, model: str, fallback_emojis: dict = None
) -> list:
    return _call_gemini_for_json(
        api_key, model, build_prompt(items, fallback_emojis or {})
    )


def group_same_events(candidates: list, api_key: str, model: str):
    data = _call_gemini_for_json(api_key, model, build_grouping_prompt(candidates))
    if data is None:
        return None

    groups = []
    for g in data:
        if not isinstance(g, dict):
            continue
        ids = g.get("ids")
        if not isinstance(ids, list):
            continue
        clean = [str(x) for x in ids if x is not None and str(x).strip()]
        if len(clean) >= 2:
            groups.append(clean)
    return groups


def parse_json_array(text: str):
    """Parse a JSON array from model output, tolerating markdown fences."""
    text = (text or "").strip()

    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    data = None
    try:
        data = json.loads(text)
    except Exception:
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            try:
                data = json.loads(text[start : end + 1])
            except Exception:
                return None
        else:
            return None

    if isinstance(data, dict):
        for key in ("items", "results", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break

    if not isinstance(data, list):
        return None

    return data


def safe_int(value) -> int:
    try:
        number = int(value)
    except Exception:
        return 0
    return max(0, min(10, number))
