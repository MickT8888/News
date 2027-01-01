"""Policy keyword alerts -> Telegram. Standard library only.

Checks each source, finds new items that mention a word in keywords.txt,
and sends one Telegram message per item. seen.json remembers what was checked.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "seen.json"
KEYWORDS_FILE = HERE / "keywords.txt"
SUPPLY_FILE = HERE / "supply_words.txt"
TELEGRAM = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
TZ = ZoneInfo("Australia/Sydney")
FAILS_BEFORE_WARNING = 6
MAX_SEEN = 1000

FR = "https://www.federalregister.gov/api/v1/documents.json?" + urllib.parse.urlencode(
    [("per_page", "40"), ("order", "newest")]
    + [("conditions[agencies][]", a) for a in (
        "industry-and-security-bureau",
        "trade-representative-office-of-united-states")]
    + [("fields[]", f) for f in (
        "title", "abstract", "html_url", "publication_date", "document_number")]
)

SOURCES = [
    ("Trump on Truth Social", "rss", "https://www.trumpstruth.org/feed"),
    ("White House: Presidential Actions", "rss", "https://www.whitehouse.gov/presidential-actions/feed/"),
    ("White House: Fact Sheets", "rss", "https://www.whitehouse.gov/fact-sheets/feed/"),
    ("White House: Statements", "rss", "https://www.whitehouse.gov/briefings-statements/feed/"),
    ("Federal Register: Commerce and USTR", "fr", FR),
    ("News: Northern Miner", "rss", "https://www.northernminer.com/feed/"),
    ("News: Mining Technology", "rss", "https://www.mining-technology.com/feed/"),
    ("News: Mining Zimbabwe", "rss", "https://miningzimbabwe.com/feed/"),
    ("News: Copperbelt Katanga Mining (DRC, Zambia)", "rss", "https://copperbeltkatangamining.com/feed/"),
    ("News: Antara (Indonesia)", "rss", "https://en.antaranews.com/rss/business-investment.xml"),
]

# News sites mention metals all day, so their stories must also match a line
# in supply_words.txt, in the same sentence. Government sources skip this rule.
NEWS_HOSTS = {urllib.parse.urlsplit(u).hostname.removeprefix("www.")
              for n, _, u in SOURCES if n.startswith("News:")}
NEWS_TEXT = 900  # read the headline and opening only, to skip "related story" links


def fetch(url, data=None):
    if "antaranews.com" in url and re.search(r"paged=(?!1$)", url):
        raise urllib.error.HTTPError(url, 404, "This feed has no older pages", {}, None)
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": "Mozilla/5.0 (compatible; policy-keyword-alerts/1.0)"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read()


def clean(text):
    text = re.sub(r"(?is)<(script|style|nav)\b.*?</\1>", " ", text or "")
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip()


def parse_rss(raw):
    items = []
    for it in ET.fromstring(raw.strip()).iter("item"):
        def get(tag):
            return it.findtext(tag) or ""
        body = get("{http://purl.org/rss/1.0/modules/content/}encoded") or get("description")
        link = get("link").strip()
        try:
            when = parsedate_to_datetime(get("pubDate")).astimezone(TZ).strftime("%a %d %b, %I:%M %p Sydney")
        except (ValueError, TypeError):
            when = ""
        items.append({"id": get("guid").strip() or link, "title": clean(get("title")),
                      "text": clean(body), "link": link, "when": when})
    return items


def parse_fr(raw):
    return [{"id": d["document_number"], "title": clean(d["title"]),
             "text": clean(d.get("abstract")), "link": d["html_url"],
             "when": "Published " + (d.get("publication_date") or "")}
            for d in json.loads(raw)["results"]]


def load_keywords():
    words, ignore = [], []
    for line in KEYWORDS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-"):
            ignore.append(line[1:].strip())
        else:
            words.append(line)
    return words, ignore


def pattern(phrase):
    body = r"\s+".join(re.escape(p) for p in phrase.split())
    return re.compile(r"(?<!\w)" + body + r"(?:s|es)?(?!\w)", re.I)


def load_supply():
    """Each line is a rule: parts joined by +, options split by /, * for any ending."""
    rules = []
    if not SUPPLY_FILE.exists():
        return rules
    for line in SUPPLY_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rules.append([
                re.compile(r"(?<!\w)(?:" + "|".join(
                    r"\s+".join(re.escape(p).replace(r"\*", r"\w*") for p in option.split())
                    for option in part.split("/") if option.strip()) + r")(?!\w)", re.I)
                for part in line.split("+") if part.strip()])
    return rules


def is_news(item):
    host = (urllib.parse.urlsplit(item["link"]).hostname or "").removeprefix("www.")
    return host in NEWS_HOSTS


def find_news(item, words, ignore):
    text = item["title"] + ". " + item["text"][:NEWS_TEXT]
    for phrase in ignore:
        text = pattern(phrase).sub(" ", text)
    rules = load_supply()
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        hits = [w for w in words if pattern(w).search(sentence)]
        if hits and any(all(p.search(sentence) for p in rule) for rule in rules):
            return hits + ["supply news"], sentence[:400]
    return [], ""


def find_matches(item, words, ignore):
    """Return (matched keywords, snippet around the first one)."""
    if is_news(item):
        return find_news(item, words, ignore)
    text = item["title"] + " | " + item["text"]
    for phrase in ignore:
        text = pattern(phrase).sub(" ", text)
    hits = [(m.start(), w) for w in words if (m := pattern(w).search(text))]
    if not hits:
        return [], ""
    # Prefer a snippet from the body, since the title is shown separately.
    body_from = len(item["title"])
    spots = [m.start() for w in words if (m := pattern(w).search(text, body_from))]
    at = min(spots) if spots else min(hits)[0]
    start, end = max(0, at - 150), min(len(text), at + 300)
    snippet = ("..." if start else "") + text[start:end].strip(" |") + ("..." if end < len(text) else "")
    return [w for _, w in hits], snippet


def telegram(method, token, **params):
    data = urllib.parse.urlencode(params).encode()
    return json.loads(fetch(f"{TELEGRAM}/bot{token}/{method}", data))


def send(token, chat, text):
    for attempt in range(3):
        try:
            telegram("sendMessage", token, chat_id=chat, text=text[:4000],
                     disable_web_page_preview="true")
            time.sleep(1)
            return True
        except urllib.error.HTTPError as e:
            print(f"Telegram refused the message: HTTP {e.code}")
            if e.code != 429:
                return False
            time.sleep(10)
        except OSError:
            print("Telegram could not be reached")
            time.sleep(3)
    return False


def reply_with_chat_id(token):
    """Setup helper: tell anyone who has messaged the bot their own chat ID."""
    updates = telegram("getUpdates", token).get("result", [])
    chats = {u["message"]["chat"]["id"] for u in updates if "message" in u}
    if not chats:
        sys.exit("Send your bot any message in Telegram, then run this again.")
    for chat in chats:
        send(token, chat, f"Your chat ID is {chat}\n\nSave it in GitHub as a secret "
                          "named TELEGRAM_CHAT_ID, then run the bot again.")
    sys.exit("Chat ID sent to you in Telegram. Save it as TELEGRAM_CHAT_ID, then run again.")


def alert_text(name, item, matched, snippet):
    lines = [f"ALERT: {', '.join(matched[:6])}", name, item["when"], "", item["title"]]
    if snippet:
        lines += ["", snippet]
    return "\n".join(lines + ["", item["link"]])


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token:
        sys.exit("Missing secret: TELEGRAM_BOT_TOKEN")
    if not chat:
        reply_with_chat_id(token)

    words, ignore = load_keywords()
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    first_run = not state
    seen_all, fails = state.setdefault("seen", {}), state.setdefault("fails", {})
    report, samples, added = [], [], []
    trouble = False

    for name, kind, url in SOURCES:
        try:
            items = (parse_rss if kind == "rss" else parse_fr)(fetch(url))
            if not items:
                raise ValueError("feed was empty")
        except Exception as e:  # one broken source must not stop the others
            print(f"{name}: FAILED ({type(e).__name__}: {e})")
            report.append(f"NOT WORKING: {name}")
            fails[name] = fails.get(name, 0) + 1
            if fails[name] == FAILS_BEFORE_WARNING:
                send(token, chat, f"Warning: I can't read {name}. "
                                  f"The last {FAILS_BEFORE_WARNING} checks failed, so you may be missing alerts from it.")
            continue
        fails.pop(name, None)
        report.append(f"OK: {name}")

        new_source = name not in seen_all
        if new_source and not first_run:
            added.append(name)
        seen = seen_all.setdefault(name, [])
        known = set(seen)
        count = 0
        for item in reversed(items):  # oldest first
            if item["id"] in known:
                continue
            matched, snippet = find_matches(item, words, ignore)
            if matched and new_source:
                samples.append(alert_text(name, item, matched, snippet))
            elif matched:
                if not send(token, chat, alert_text(name, item, matched, snippet)):
                    trouble = True
                    continue  # stays unseen, so the next run retries it
                count += 1
            seen.append(item["id"])
            known.add(item["id"])
        seen_all[name] = seen[-MAX_SEEN:]
        print(f"{name}: {len(items)} items, {count} alerts sent")

    if first_run:
        ok = send(token, chat, "Your policy alert bot is running.\n\n" + "\n".join(report)
                  + f"\n\nWatching {len(words)} keywords. "
                  + ("Here is a recent match as an example:" if samples else "No recent matches."))
        if not ok:
            sys.exit("Could not message you. Check both secrets, and that you've messaged the bot once.")
        if samples:
            send(token, chat, samples[-1])

    if added:
        send(token, chat, "Now also watching:\n\n" + "\n".join(added)
             + "\n\nYou'll get alerts for new stories from here on.")

    STATE_FILE.write_text(json.dumps(state, indent=1))
    if trouble:
        sys.exit("Some alerts could not be sent. They will be retried on the next run.")


if __name__ == "__main__":
    main()
