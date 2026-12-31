"""Morning summary: one Telegram digest of every match since the last summary.

GitHub's timer is often late or skips a run, so summary.yml tries many times
each morning. This script sends once, on the first try after SEND_FROM.
"""
import os
import sys
from datetime import datetime, time, timedelta

import bot
import search

SEND_FROM = time(6, 30)  # Sydney time
SEND_UNTIL = time(12, 0)
STATE = bot.HERE / "last_summary.txt"
MAX_RESULTS = 40


def last_sent():
    try:
        return datetime.fromisoformat(STATE.read_text().strip()).astimezone(bot.TZ)
    except (OSError, ValueError):
        return None


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        sys.exit("Missing secret: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")

    manual = os.environ.get("MANUAL") == "true"
    now = datetime.now(bot.TZ)
    last = last_sent()
    if not manual:
        if not SEND_FROM <= now.time() <= SEND_UNTIL:
            print("Not summary time yet.")
            return
        if last and last.date() == now.date():
            print("Today's summary was already sent.")
            return

    since = now - timedelta(hours=24)
    if last and not manual and last > now - timedelta(days=3):
        since = last  # carry on from the last summary, so nothing falls in a gap

    words, ignore = bot.load_keywords()
    results, problems = [], []
    for name, kind, url in bot.SOURCES:
        try:
            items = search.collect(name, kind, url, since.date() - timedelta(days=1), now.date())
        except Exception as e:  # one broken source must not stop the others
            print(f"{name}: FAILED ({type(e).__name__}: {e})")
            problems.append(name)
            continue
        for item in items:
            when = item["dt"]
            if kind == "fr":
                # Only a US date is given; it comes out about 12:45 am Sydney the next day.
                when += timedelta(hours=24, minutes=45)
            if not since < when <= now:
                continue
            matched, snippet = bot.find_matches(item, words, ignore)
            if matched:
                results.append((when, name, kind, item, matched, snippet))
    if len(problems) == len(bot.SOURCES):
        sys.exit("No source could be read. The next try will have another go.")

    results.sort(key=lambda r: r[0], reverse=True)
    counts = {}
    for r in results:
        for w in r[4]:
            counts[w] = counts.get(w, 0) + 1
    top = sorted(counts.items(), key=lambda c: -c[1])[:8]

    message = f"MORNING SUMMARY: {now:%a %d %b %Y}\nSince {since:%a %I:%M %p} Sydney time\n"
    message += f"{len(results)} matches" if results else "No keyword matches. The bot is running normally."
    if top:
        message += "\nMost mentioned: " + ", ".join(f"{w} ({n})" for w, n in top)
    if len(results) > MAX_RESULTS:
        message += f"\nShowing the newest {MAX_RESULTS}."
    if problems:
        message += "\nCould not read: " + ", ".join(problems)

    ok = True
    for when, name, kind, item, matched, snippet in results[:MAX_RESULTS]:
        text = snippet if "Truth Social" in name else item["title"]
        text = text if len(text) <= 220 else text[:217] + "..."
        stamp = "Published overnight" if kind == "fr" else f"{when:%a %I:%M %p}"
        entry = f"\n\n{stamp} | {name}\n[{', '.join(matched[:5])}]\n{text}\n{item['link']}"
        if len(message) + len(entry) > search.CHUNK:
            ok = bot.send(token, chat, message.strip()) and ok
            message = ""
        message += entry
    ok = bot.send(token, chat, message.strip()) and ok
    if not ok:
        sys.exit("The summary could not be sent in full.")
    if not manual:
        STATE.write_text(now.isoformat() + "\n")
    print(f"Summary sent: {len(results)} matches.")


if __name__ == "__main__":
    main()
