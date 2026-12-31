"""Search past days for keywords and send the results to Telegram.

Uses the same sources, keywords and secrets as bot.py. It never changes
seen.json, so normal alerts carry on unaffected.
"""
import os
import re
import sys
import time
import urllib.error
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime

import bot

MAX_DAYS = 62
MAX_PAGES = 15
MAX_RESULTS = 80
CHUNK = 3800


def parse_day(text, today):
    """Accept 7 (days back), 20/12/2026 or 2026-12-20."""
    text = text.strip()
    if re.fullmatch(r"\d{1,3}", text):
        return today - timedelta(days=int(text))
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    sys.exit(f"I can't read the date '{text}'. Use 20/12/2026, or a number of days such as 7.")


def rss_items(raw):
    """bot.parse_rss, plus the Sydney date and time of each item."""
    out = []
    nodes = ET.fromstring(raw.strip()).iter("item")
    for node, item in zip(nodes, bot.parse_rss(raw)):
        try:
            item["dt"] = parsedate_to_datetime(node.findtext("pubDate") or "").astimezone(bot.TZ)
        except (ValueError, TypeError):
            continue
        out.append(item)
    return out


def truth_items(url, start, end):
    # One request per day. Pad by a day because US and Sydney dates differ.
    day, items = start - timedelta(days=1), []
    while day <= end:
        items += rss_items(bot.fetch(f"{url}?start_date={day}&end_date={day}"))
        day += timedelta(days=1)
        time.sleep(0.5)
    return items


def whitehouse_items(url, start, end):
    items = []
    for page in range(1, MAX_PAGES + 1):
        try:
            batch = rss_items(bot.fetch(f"{url}?paged={page}"))
        except urllib.error.HTTPError as e:
            if e.code == 404 and page > 1:
                break  # no more pages
            raise
        items += batch
        if not batch or min(i["dt"].date() for i in batch) < start:
            break
        time.sleep(0.5)
    return items


def register_items(url, start, end):
    url = url.replace("per_page=40", "per_page=1000")
    url += (f"&conditions%5Bpublication_date%5D%5Bgte%5D={start}"
            f"&conditions%5Bpublication_date%5D%5Blte%5D={end}")
    items = bot.parse_fr(bot.fetch(url))
    for i in items:
        i["dt"] = datetime.strptime(i["when"], "Published %Y-%m-%d").replace(tzinfo=bot.TZ)
    return items


def collect(name, kind, url, start, end):
    if kind == "fr":
        items = register_items(url, start, end)
    elif "Truth Social" in name:
        items = truth_items(url, start, end)
    else:
        items = whitehouse_items(url, start, end)
    unique = {i["id"]: i for i in items if start <= i["dt"].date() <= end}
    return list(unique.values())


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        sys.exit("Missing secret: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    today = datetime.now(bot.TZ).date()
    start = parse_day(os.environ.get("SEARCH_FROM", "").strip() or "7", today)
    end = min(parse_day(os.environ.get("SEARCH_TO", "").strip() or "0", today), today)
    if start > end:
        sys.exit("The start date is after the end date.")
    if (end - start).days > MAX_DAYS:
        sys.exit(f"Please search {MAX_DAYS} days or fewer at a time.")

    words, ignore = bot.load_keywords()
    typed = [w.strip() for w in os.environ.get("SEARCH_WORDS", "").split(",") if w.strip()]
    words = typed or words

    results, problems = [], []
    for name, kind, url in bot.SOURCES:
        try:
            items = collect(name, kind, url, start, end)
        except Exception as e:  # one broken source must not stop the others
            print(f"{name}: FAILED ({type(e).__name__}: {e})")
            problems.append(name)
            continue
        found = 0
        for item in items:
            matched, snippet = bot.find_matches(item, words, ignore)
            if matched:
                found += 1
                results.append((item["dt"], name, kind, item, matched, snippet))
        print(f"{name}: {len(items)} items in range, {found} matches")

    results.sort(key=lambda r: r[0], reverse=True)
    head = [f"SEARCH: {start:%d %b %Y} to {end:%d %b %Y}",
            "Words: " + (", ".join(typed) if typed else "your keyword list"),
            f"{len(results)} matches"]
    if len(results) > MAX_RESULTS:
        head.append(f"Showing the newest {MAX_RESULTS}. Try fewer days or words for the rest.")
    if problems:
        head.append("Could not search: " + ", ".join(problems))

    message = "\n".join(head)
    ok = True
    for dt, name, kind, item, matched, snippet in results[:MAX_RESULTS]:
        when = f"{dt:%d %b}" if kind == "fr" else f"{dt:%d %b, %I:%M %p}"
        text = snippet if "Truth Social" in name else item["title"]
        text = text if len(text) <= 220 else text[:217] + "..."
        entry = f"\n\n{when} | {name}\n[{', '.join(matched[:5])}]\n{text}\n{item['link']}"
        if len(message) + len(entry) > CHUNK:
            ok = bot.send(token, chat, message) and ok
            message = ""
        message += entry
    ok = bot.send(token, chat, message.strip()) and ok
    if not ok:
        sys.exit("Some results could not be sent to Telegram.")


if __name__ == "__main__":
    main()
