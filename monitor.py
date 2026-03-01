#!/usr/bin/env python3
"""
Competitor Changelog Monitor
Scrapes competitor changelogs weekly and sends a Telegram digest.
Schedule: every Monday at 9am via cron.
"""

import os
import subprocess
import sys
import re
import json
import time
import html as html_lib
from datetime import datetime, timedelta, date
from typing import Optional


# ─── Install dependencies if missing ──────────────────────────────────────────
def _ensure_packages():
    needed = []
    try:
        import requests  # noqa
    except ImportError:
        needed.append("requests")
    try:
        import bs4  # noqa
    except ImportError:
        needed.append("beautifulsoup4")
    try:
        import lxml  # noqa
    except ImportError:
        needed.append("lxml")
    if needed:
        print(f"Installing packages: {', '.join(needed)}")
        subprocess.check_call([sys.executable, "-m", "pip", "install"] + needed + ["-q"])


_ensure_packages()

import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402


# ─── Configuration ────────────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "8745165937:AAE3SZU1HbGHkNVfNaZ6LrbDdPbfQuemCUk")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "836506768")

LOOKBACK_DAYS = 7

COMPETITORS = [
    {
        "name": "PagerDuty",
        "emoji": "🔴",
        "url": "https://support.pagerduty.com/main/changelog",
    },
    {
        "name": "Incident.io",
        "emoji": "🟠",
        "url": "https://incident.io/changelog",
    },
    {
        "name": "Squadcast",
        "emoji": "🟡",
        "url": "https://www.squadcast.com/categories/squadcast-updates-home",
    },
    {
        "name": "Zenduty (Xurrent IMR)",
        "emoji": "🔵",
        "url": "https://www.xurrent.com/product-updates",
    },
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    # Omit brotli (br) — requests doesn't decode it; gzip/deflate are handled automatically
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
}

# Short strings that are clearly navigation noise, not update titles
NAV_NOISE = {
    "all blogs", "all posts", "read more", "view all", "load more",
    "see all", "learn more", "get started", "sign up", "log in",
    "login", "home", "blog", "changelog", "updates", "news",
    "previous", "next", "back", "rss", "search",
    # Sidebar / widget headings
    "recent posts", "latest posts", "popular posts", "featured",
    "latest blog", "latest update", "latest news",
    # Link fragments
    "or watch this", "watch this", "watch demo", "short demo video",
    "open latest post",
}


# ─── Date parsing ─────────────────────────────────────────────────────────────
MONTH_MAP = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
    "oct": 10, "nov": 11, "dec": 12,
}

# Regex fragments — note (?!\d) instead of \b at end so "2026added" still matches
_MONTH_LONG = (
    r"January|February|March|April|May|June|July|August|"
    r"September|October|November|December"
)
_MONTH_SHORT = r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_MONTHS = f"(?:{_MONTH_LONG}|{_MONTH_SHORT})"


def parse_date(text: str) -> Optional[date]:
    """Extract the first recognizable date from a text string."""
    if not text:
        return None

    # ISO: 2025-01-15 or 2025/01/15
    m = re.search(r'\b(202[3-9])[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?!\d)', text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass

    # Month DD, YYYY  (e.g. "January 5, 2025" or "Jan 5th, 2025")
    m = re.search(
        rf'\b({_MONTHS})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(202[3-9])(?!\d)',
        text, re.IGNORECASE
    )
    if m:
        try:
            mn = MONTH_MAP.get(m.group(1).lower())
            if mn:
                return date(int(m.group(3)), mn, int(m.group(2)))
        except ValueError:
            pass

    # DD Month YYYY  (e.g. "5 January 2025")
    m = re.search(
        rf'\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTHS})\.?\s+(202[3-9])(?!\d)',
        text, re.IGNORECASE
    )
    if m:
        try:
            mn = MONTH_MAP.get(m.group(2).lower())
            if mn:
                return date(int(m.group(3)), mn, int(m.group(1)))
        except ValueError:
            pass

    # MM/DD/YYYY
    m = re.search(r'\b(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])/(202[3-9])(?!\d)', text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            pass

    # Relative: "X days ago"
    m = re.search(r'\b(\d+)\s+days?\s+ago\b', text, re.IGNORECASE)
    if m:
        days_ago = int(m.group(1))
        if days_ago <= LOOKBACK_DAYS:
            return (datetime.now() - timedelta(days=days_ago)).date()

    return None


def is_recent(d: Optional[date]) -> bool:
    if d is None:
        return False
    cutoff = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).date()
    today = datetime.now().date()
    return cutoff <= d <= today


# ─── Page fetching ────────────────────────────────────────────────────────────
def fetch_with_requests(url: str) -> Optional[str]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        content = resp.text
        if len(content.strip()) < 300:
            return None
        return content
    except Exception as e:
        print(f"      requests error: {e}")
        return None


def fetch_with_curl(url: str) -> Optional[str]:
    try:
        result = subprocess.run(
            [
                "curl", "-sL",
                "-A", HEADERS["User-Agent"],
                "-H", f"Accept: {HEADERS['Accept']}",
                "-H", f"Accept-Language: {HEADERS['Accept-Language']}",
                "-H", "Cache-Control: no-cache",
                "--max-time", "25",
                "--compressed",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0 and len(result.stdout.strip()) > 200:
            return result.stdout
        print(f"      curl rc={result.returncode}: {result.stderr[:120]}")
        return None
    except Exception as e:
        print(f"      curl exception: {e}")
        return None


def fetch_page(url: str) -> Optional[str]:
    print(f"    Fetching {url}")
    html = fetch_with_requests(url)
    if html:
        print(f"    Got {len(html):,} chars via requests")
        return html
    print("    Falling back to curl …")
    html = fetch_with_curl(url)
    if html:
        print(f"    Got {len(html):,} chars via curl")
    return html


# ─── Changelog extraction ─────────────────────────────────────────────────────
def _clean(t: str) -> str:
    return re.sub(r'\s+', ' ', t).strip()


def _is_noise(title: str) -> bool:
    """Return True if this title is clearly navigation/UI noise."""
    t = title.strip().lower()
    if not t or len(t) < 6:
        return True
    if t in NAV_NOISE:
        return True
    # Titles that are just a date string are noise (the date IS the date field)
    if parse_date(title) is not None and len(title.strip()) < 30:
        return True
    # Form submission messages
    if re.match(r'^(oops!|thank you!)', t):
        return True
    return False


def _try_json_ld(html: str) -> list:
    """Extract dates from JSON-LD structured data."""
    soup = BeautifulSoup(html, "lxml")
    entries = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            items = data if isinstance(data, list) else [data]
            for item in items:
                ds = item.get("datePublished") or item.get("dateModified") or ""
                d = parse_date(ds)
                if is_recent(d):
                    title = item.get("headline") or item.get("name") or ""
                    entries.append({"date": d, "title": _clean(title), "text": ""})
        except Exception:
            pass
    return entries


def extract_updates(html: str) -> list:
    """
    Parse HTML and return recent changelog entries as list of
    {date: date, title: str, text: str}.

    Strategy:
    1. JSON-LD structured data (most reliable)
    2. <time datetime="..."> elements
    3. Line-by-line scan of visible text — most robust for diverse layouts
    """
    results = []
    seen: set = set()
    cutoff = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).date()

    # Strategy 1: JSON-LD
    for entry in _try_json_ld(html):
        key = (entry["date"], entry["title"][:50])
        if key not in seen and not _is_noise(entry["title"]):
            seen.add(key)
            results.append(entry)

    # Strategy 2: <time> elements
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    for time_el in soup.find_all("time", attrs={"datetime": True}):
        d = parse_date(time_el.get("datetime", "")) or parse_date(time_el.get_text())
        if not is_recent(d):
            continue
        # Find title by walking to nearest heading sibling/parent
        container = time_el.find_parent(["article", "section", "li"]) or time_el.parent
        title = ""
        if container:
            for htag in ["h1", "h2", "h3", "h4", "strong"]:
                h = container.find(htag)
                if h:
                    candidate = _clean(h.get_text())
                    if not _is_noise(candidate):
                        title = candidate
                        break
        if not title:
            title = f"Update ({d})"
        key = (d, title[:50])
        if key not in seen:
            seen.add(key)
            results.append({"date": d, "title": title[:160], "text": ""})

    # Strategy 3: Line-by-line scan of visible text
    # Strip nav-like structural elements first
    for tag in soup(["nav", "footer", "header", "aside"]):
        tag.decompose()

    full_text = soup.get_text(separator="\n", strip=True)
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]

    for i, line in enumerate(lines):
        d = parse_date(line)
        if not is_recent(d):
            continue

        # Look for the title in nearby lines (prefer lines before the date line,
        # then try lines after)
        title = ""

        # Generic page-level headings that are NOT update titles
        _PAGE_TITLES = re.compile(
            r'^(Platform Release Notes?|Changelog.*|Release Notes?|Blog|'
            r'All (?:Posts|Updates|Blogs)|What\'s New)$',
            re.IGNORECASE
        )
        _SKIP_TAGS = re.compile(
            r'^(added|improved|fixed|new|beta|deprecated|removed|updated|'
            r'\d+\s+Min\s+Read|News|Security|Automation|Updates?|Blog|Category|'
            r'Service Management|Read more|Open latest post|'
            # Single-word category/product labels common in changelogs
            r'Integrations?|Retrospectives?|Workflows?|Configuration|Others?|'
            r'Platform|Startup|On-Call|On\s+Call|Solutions?|Pricing|'
            r'Search\.\.\.|Search)$',
            re.IGNORECASE
        )

        def _candidate_ok(c: str, prev_line_date=None) -> bool:
            """True if c looks like an update title rather than nav/noise."""
            if parse_date(c) is not None:
                return False  # c itself is a date
            if not (10 <= len(c) <= 200):
                return False
            if _is_noise(c) or _SKIP_TAGS.match(c) or _PAGE_TITLES.match(c):
                return False
            # If the immediately preceding line is a DIFFERENT date, this
            # candidate belongs to that entry, not ours
            if prev_line_date is not None and prev_line_date != d:
                return False
            # Skip two-word proper names (author bylines like "Jacob Roscoe")
            if re.match(r'^[A-Z][a-z]+\s+[A-Z][a-z]+$', c):
                return False
            return True

        # Check lines before the date (scan old→new so last valid match wins,
        # giving preference to the line immediately above the date)
        for j in range(max(0, i - 4), i):
            prev_d = parse_date(lines[j - 1]) if j > 0 else None
            if _candidate_ok(lines[j], prev_line_date=prev_d):
                title = lines[j]

        if not title:
            # Check up to 4 lines after (skip single-word update-type tags)
            for j in range(i + 1, min(len(lines), i + 5)):
                if _candidate_ok(lines[j]):
                    title = lines[j]
                    break

        if not title:
            title = f"Update ({d})"

        key = (d, title[:50])
        if key not in seen:
            seen.add(key)
            results.append({"date": d, "title": title[:160], "text": ""})

    # Sort newest first
    results.sort(key=lambda x: x["date"], reverse=True)

    # Final noise filter
    results = [r for r in results if not _is_noise(r["title"])]

    # Per-date dedup: changelogs often render each entry twice (hero + list),
    # giving us both a short feature title AND a longer description.
    # Strategy: when a date has mixed-length titles, keep only the short ones
    # (≤100 chars). They're almost always the proper feature names.
    from collections import defaultdict
    by_date: dict = defaultdict(list)
    for r in results:
        by_date[r["date"]].append(r)

    deduped = []
    for d_key in sorted(by_date, reverse=True):
        entries = by_date[d_key]
        if len(entries) <= 1:
            deduped.extend(entries)
            continue
        short = [e for e in entries if len(e["title"]) <= 100]
        if short:
            deduped.extend(short[:3])   # keep up to 3 short titles per date
        else:
            deduped.append(min(entries, key=lambda e: len(e["title"])))

    return deduped[:5]


# ─── Telegram ─────────────────────────────────────────────────────────────────
def esc(text: str) -> str:
    """Escape text for Telegram HTML mode."""
    return html_lib.escape(str(text))


def send_telegram(message: str) -> bool:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,  # keeps message compact; links still clickable
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        data = resp.json()
        if data.get("ok"):
            print("  ✓ Telegram message sent.")
            return True
        print(f"  ✗ Telegram API error: {data}")
        return False
    except Exception as e:
        print(f"  ✗ Telegram send failed: {e}")
        return False


# ─── Main ─────────────────────────────────────────────────────────────────────
def main():
    today_str = datetime.now().strftime("%B %d, %Y")
    print(f"\n{'='*60}")
    print(f" Competitor Changelog Monitor — {today_str}")
    print(f"{'='*60}\n")

    all_results: dict = {}

    for comp in COMPETITORS:
        name = comp["name"]
        print(f"{comp['emoji']}  {name}")
        try:
            html = fetch_page(comp["url"])
            if not html:
                print("    ✗ Could not fetch page")
                all_results[name] = None
            else:
                updates = extract_updates(html)
                print(f"    → {len(updates)} recent update(s) found")
                for u in updates:
                    print(f"       {u['date']}  {u['title'][:80]}")
                all_results[name] = updates
        except Exception as e:
            print(f"    ✗ Unexpected error: {e}")
            all_results[name] = None
        print()
        time.sleep(1.5)

    # ── Build Telegram message ──
    lines = [f"📊 <b>Weekly Competitor Update — {esc(today_str)}</b>\n"]
    no_updates = []
    errors = []

    for comp in COMPETITORS:
        name = comp["name"]
        emoji = comp["emoji"]
        updates = all_results.get(name)

        if updates is None:
            errors.append(f"{emoji} {name}")
        elif not updates:
            no_updates.append(name)
        else:
            lines.append(f"{emoji} <b><a href=\"{comp['url']}\">{esc(name)}</a></b>")
            for u in updates:
                date_label = u["date"].strftime("%b %d")
                title = esc(u["title"].strip())
                lines.append(f"• {date_label}: {title}")
            lines.append("")

    lines.append("━━━━━━━━━━━━━━━")
    if no_updates:
        lines.append(f"No updates this week: {esc(', '.join(no_updates))}")
    if errors:
        lines.append(f"⚠️ Could not fetch: {esc(', '.join(errors))}")

    message = "\n".join(lines)
    if len(message) > 4090:
        message = message[:4087] + "\n…"

    print("─" * 60)
    print("Message preview:\n")
    print(message)
    print("\n" + "─" * 60)

    send_telegram(message)
    print("\nDone.\n")


if __name__ == "__main__":
    main()
