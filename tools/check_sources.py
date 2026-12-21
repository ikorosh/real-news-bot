#!/usr/bin/env python3
"""
check_sources.py — quick sanity checker for RSS/Atom feeds.

Reads sources.txt with lines of the form:
    NAME | URL
Empty lines and lines starting with # are ignored.

For every URL it prints HTTP status, feed parse result, entry counts, newest
entry title/date, last-24h count, image presence, and a classification:
    OK / EMPTY / BLOCKED / NOT_FEED / ERROR

Results are also written to sources_report.csv (UTF-8 with BOM, Excel-friendly).
Never crashes on a single bad URL.

Tested on Windows PowerShell with Python 3.11.
"""

import csv
import re
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import feedparser
import requests

SOURCES_FILE = Path("sources.txt")
REPORT_FILE = Path("sources_report.csv")
TIMEOUT = 20
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

STATUS_ORDER = ["OK", "EMPTY", "BLOCKED", "NOT_FEED", "ERROR"]


def parse_sources(path: Path) -> list[tuple[str, str]]:
    """Return a list of (name, url) tuples from sources.txt."""
    if not path.exists():
        print(f"[FATAL] {path} not found. Create it with lines like: NAME | URL")
        return []

    sources: list[tuple[str, str]] = []
    with path.open("r", encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue

            # Support both '|' and the visually similar Persian/Arabic bar.
            if "|" in line:
                name, url = line.split("|", 1)
            elif "｜" in line:  # full-width pipe
                name, url = line.split("｜", 1)
            else:
                print(f"[WARN] Line {lineno} has no '|' separator: {line!r}")
                continue

            name = name.strip()
            url = url.strip()
            if not url:
                print(f"[WARN] Line {lineno} has an empty URL.")
                continue

            sources.append((name or url, url))

    return sources


def _extract_datetime(entry: dict) -> datetime | None:
    """Get a UTC datetime for an entry from the usual feed fields."""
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
            try:
                dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt
            except Exception:
                pass

    return None


def _entry_has_image(entry: dict) -> bool:
    """True if the entry carries an image in any of the common feed fields."""
    # media_content: list of dicts with url and medium/type
    for mc in entry.get("media_content", []) or []:
        if isinstance(mc, dict):
            medium = (mc.get("medium") or "").lower()
            mtype = (mc.get("type") or "").lower()
            if medium == "image" or mtype.startswith("image/"):
                return True

    # media_thumbnail: list of dicts with url
    for mt in entry.get("media_thumbnail", []) or []:
        if isinstance(mt, dict) and mt.get("url"):
            return True

    # enclosures of type image/*
    for enc in entry.get("enclosures", []) or []:
        if isinstance(enc, dict):
            etype = (enc.get("type") or "").lower()
            if etype.startswith("image/"):
                return True

    # <img> inside summary / description / content
    summary = entry.get("summary") or ""
    if not summary and entry.get("description"):
        summary = entry.get("description")
    if not summary and entry.get("content"):
        try:
            summary = entry["content"][0].get("value", "")
        except Exception:
            summary = ""

    if summary and re.search(r"<img\b", summary, flags=re.IGNORECASE):
        return True

    return False


def _looks_like_cloudflare(html_text: str) -> bool:
    low = (html_text or "").lower()
    markers = [
        "cloudflare",
        "just a moment",
        "attention required",
        "cf-browser-verification",
        "challenge-platform",
        "checking your browser",
    ]
    return any(m in low for m in markers)


def _is_feed_content_type(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return any(
        token in ct
        for token in (
            "application/rss+xml",
            "application/atom+xml",
            "application/rdf+xml",
            "application/xml",
            "text/xml",
        )
    )


def check_url(name: str, url: str) -> dict:
    """
    Fetch and inspect one URL. Returns a dict with all fields used for the
    console table and the CSV. Never raises.
    """
    result = {
        "name": name,
        "url": url,
        "status": "ERROR",
        "http_status": "",
        "is_feed": False,
        "entry_count": 0,
        "newest_title": "",
        "newest_date": "",
        "last_24h": 0,
        "has_image": False,
        "note": "",
    }

    try:
        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        result["http_status"] = "N/A"
        result["status"] = "ERROR"
        result["note"] = f"request failed: {exc.__class__.__name__}: {exc}"
        return result

    result["http_status"] = str(response.status_code)
    content_type = response.headers.get("Content-Type", "")
    body = response.content or b""
    text_preview = ""
    try:
        text_preview = response.text[:5000]
    except Exception:
        text_preview = ""

    # Blocked checks
    if response.status_code in (403, 429) or _looks_like_cloudflare(text_preview):
        result["status"] = "BLOCKED"
        result["note"] = f"blocked ({response.status_code}, {content_type or 'no content-type'})"
        return result

    if response.status_code >= 400:
        result["status"] = "ERROR"
        result["note"] = f"HTTP {response.status_code}"
        return result

    # Try to parse as a feed regardless of content-type; some servers lie.
    try:
        parsed = feedparser.parse(body)
    except Exception as exc:
        result["status"] = "NOT_FEED"
        result["note"] = f"feedparser error: {exc.__class__.__name__}: {exc}"
        return result

    version = parsed.get("version") or ""
    entries = list(parsed.get("entries") or [])
    result["is_feed"] = bool(version)

    if not version or (not entries and not _is_feed_content_type(content_type)):
        # Not a feed; try to detect Cloudflare pages that returned 200.
        if _looks_like_cloudflare(text_preview):
            result["status"] = "BLOCKED"
            result["note"] = "Cloudflare interstitial page (HTTP 200)"
        else:
            result["status"] = "NOT_FEED"
            result["note"] = f"not a feed ({content_type or 'no content-type'})"
        return result

    result["entry_count"] = len(entries)

    if not entries:
        result["status"] = "EMPTY"
        result["note"] = "feed parsed but contains no entries"
        return result

    # Newest entry + last-24h count
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)

    dated_entries: list[tuple[datetime, dict]] = []
    for entry in entries:
        dt = _extract_datetime(entry)
        if dt is not None:
            dated_entries.append((dt, entry))

    last_24h = sum(1 for dt, _ in dated_entries if dt >= cutoff)
    result["last_24h"] = last_24h

    if dated_entries:
        newest_dt, newest_entry = max(dated_entries, key=lambda x: x[0])
        result["newest_title"] = (newest_entry.get("title") or "").strip()
        result["newest_date"] = newest_dt.isoformat()
    else:
        # No dates at all: fall back to the first entry for title only.
        first = entries[0]
        result["newest_title"] = (first.get("title") or "").strip()
        result["newest_date"] = ""

    result["has_image"] = any(_entry_has_image(e) for e in entries)

    result["status"] = "OK"
    result["note"] = ""
    return result


def print_results(results: list[dict]) -> None:
    """Print a readable table sorted by status."""
    order = {s: i for i, s in enumerate(STATUS_ORDER)}
    sorted_results = sorted(
        results,
        key=lambda r: (order.get(r["status"], 99), r["name"].lower()),
    )

    print()
    print("=" * 110)
    print(f"{'STATUS':<9} {'HTTP':<5} {'ENTRIES':<7} {'24H':<4} {'IMG':<4} {'NAME':<24} URL")
    print("-" * 110)

    for r in sorted_results:
        entries = str(r["entry_count"])
        img = "yes" if r["has_image"] else "no"
        http = r["http_status"] or "-"
        print(
            f"{r['status']:<9} {http:<5} {entries:<7} "
            f"{str(r['last_24h']):<4} {img:<4} {r['name'][:24]:<24} {r['url']}"
        )

    print("-" * 110)
    print()
    print("Newest entry per source:")
    for r in sorted_results:
        title = r["newest_title"] or "(no title)"
        date = r["newest_date"] or "(no date)"
        note = f" [{r['note']}]" if r["note"] else ""
        print(f"- [{r['status']}] {r['name']}")
        print(f"    newest: {date}  {title[:90]}")
        if note:
            print(f"    note:  {note}")

    print()
    counts: dict[str, int] = {}
    for r in sorted_results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    summary = ", ".join(f"{k}={counts.get(k, 0)}" for k in STATUS_ORDER)
    print(f"Summary: {len(results)} source(s) checked -> {summary}")


def write_csv(results: list[dict], path: Path) -> None:
    """Write results to CSV, UTF-8 with BOM so Excel opens Persian correctly."""
    fieldnames = [
        "status",
        "http_status",
        "is_feed",
        "entry_count",
        "last_24h",
        "has_image",
        "newest_date",
        "newest_title",
        "name",
        "url",
        "note",
    ]

    order = {s: i for i, s in enumerate(STATUS_ORDER)}
    sorted_results = sorted(
        results,
        key=lambda r: (order.get(r["status"], 99), r["name"].lower()),
    )

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in sorted_results:
            writer.writerow({k: r.get(k, "") for k in fieldnames})


def main() -> int:
    print(f"Reading {SOURCES_FILE} ...")
    sources = parse_sources(SOURCES_FILE)

    if not sources:
        print("No sources to check. Exiting.")
        return 1

    print(f"Checking {len(sources)} source(s)...")
    results: list[dict] = []

    for idx, (name, url) in enumerate(sources, start=1):
        print(f"[{idx}/{len(sources)}] {name}  {url}")
        result = check_url(name, url)
        results.append(result)
        print(
            f"    -> {result['status']}  "
            f"HTTP={result['http_status']}  "
            f"entries={result['entry_count']}  "
            f"24h={result['last_24h']}  "
            f"img={'yes' if result['has_image'] else 'no'}"
            + (f"  note={result['note']}" if result["note"] else "")
        )

    print_results(results)

    try:
        write_csv(results, REPORT_FILE)
        print(f"CSV report saved: {REPORT_FILE.resolve()}")
    except Exception as exc:
        print(f"[WARN] Could not write CSV: {exc}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
