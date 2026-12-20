#!/usr/bin/env python3
"""Arsenal biljett-påminnelser.

Läser Arsenals sidor "Ticket Information" (hittas via arsenal.com/sitemap.xml) för herrlagets
matcher, hemma och borta, och
  * skriver en kalenderfil (arsenal-biljetter.ics) med larm: lottning öppnar/stänger,
    resultat, Ticket Exchange och bortaförsäljning som din poängnivå räcker till,
  * skickar Mac-notiser när något nytt dyker upp och strax innan något öppnar (bara på en Mac).

Körs av GitHub Actions var 30:e minut; kalenderfilen publiceras med GitHub Pages och prenumereras på i iCloud.

Skriptet läser bara offentliga sidor. Det loggar aldrig in, anmäler dig aldrig och köper ingenting.

Kör:  python3 arsenal_biljetter.py            (vanlig körning)
      python3 arsenal_biljetter.py --lista    (visa vad som hittas, inga notiser)
"""
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

# ---- Inställningar ----------------------------------------------------------------------
MEDLEMSNIVA = "Red"                      # Red / Silver
MEDLEM_SEDAN = dt.date(2026, 12, 20)     # för köpspärrar ("membership after ...")
BORTAPOANG = 0                           # dina bortapoäng; höj när du får fler
DAGAR_BAKAT = 150                        # hur gamla biljettsidor som läses
# Tillfälliga testhändelser (tas bort efter testet): (start i svensk tid, rubrik)
TESTHANDELSER = [(dt.datetime(2026, 12, 20, 22, 30), "🧪 Test: Arsenal-larm")]
# -----------------------------------------------------------------------------------------

UK = ZoneInfo("Europe/London")
SE = ZoneInfo("Europe/Stockholm")
DIR = Path(__file__).resolve().parent
STATE = DIR / "state.json"
ICS = DIR / "kalender" / "arsenal-biljetter.ics"
UA = "Mozilla/5.0"
SITEMAP = "https://www.arsenal.com/sitemaps/articles/{}/sitemap.xml"
HUB = "https://mytickets.arsenal.com/ballot-activity"
EXCHANGE = "https://www.eticketing.co.uk/arsenal/Events"

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


def fetch(url):
    import time
    time.sleep(1.5)  # snällt mot arsenal.com
    r = subprocess.run(["curl", "-sfL", "--max-time", "40", "--retry", "2", "-A", UA, url],
                       capture_output=True, check=True)
    return r.stdout.decode("utf-8", "replace")


def page_text(h):
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", h, flags=re.S)
    t = re.sub(r"<br\s*/?>|</(p|div|h\d|li|tr|td|th)>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t)).replace("\xa0", " ")
    lines = [ln.strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def parse_time(s):
    """'12pm', '10 am', '4:30pm', '3pm' -> (h, m). None om ingen tid."""
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", s or "", re.I)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    ap = m.group(3).lower()
    if not (1 <= h <= 12 and 0 <= mi <= 59):
        return None
    if ap == "pm" and h != 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return h, mi


def guess_year(month, day, ref):
    """Datum utan år: välj året som ligger närmast referensdatumet."""
    best = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = dt.date(y, month, day)
        except ValueError:
            continue
        if best is None or abs((d - ref).days) < abs((best - ref).days):
            best = d
    return best


def uk_dt(date, hm):
    h, m = hm if hm else (10, 0)
    return dt.datetime(date.year, date.month, date.day, h, m, tzinfo=UK)


MD_RE = r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})"


def md_after(label, text, ref):
    """Hitta 'label ... <Month> <day>, <tid>' och returnera UK-datetime."""
    m = re.search(re.escape(label) + r"[^\n]*?" + MD_RE + r"([^\n]*)", text, re.I)
    if not m:
        return None
    d = guess_year(MONTHS[m.group(1).lower()], int(m.group(2)), ref)
    return uk_dt(d, parse_time(m.group(3)))


def parse_page(slug, text, published):
    info = {"slug": slug, "url": f"https://www.arsenal.com/ticket-information/{slug}"}
    t = re.search(r"Ticket Information:\s*([^\n]+)", text, re.I)
    info["title"] = (t.group(1).split("|")[0].strip() if t else slug)
    info["home"] = info["title"].lower().startswith("arsenal v")

    # Avspark: "... on Saturday, February 6 at 3pm"
    k = re.search(r"Below is ticketing information[^\n]*?" + MD_RE + r"(?:\s*at\s*([^\n.(]+))?", text, re.I)
    if k:
        d = guess_year(MONTHS[k.group(1).lower()], int(k.group(2)), published)
        info["kickoff"] = uk_dt(d, parse_time(k.group(3)) or (15, 0))
        comp = re.search(r"for our (.+?) (?:fixture|tie|match) against", text, re.I)
        info["competition"] = comp.group(1) if comp else ""

    # Köpspärr för nya medlemmar
    e = re.search(r"purchase an Arsenal membership after\s+\w+,\s*" + MD_RE + r",?\s*(\d{4})", text, re.I)
    if e:
        info["embargo"] = dt.date(int(e.group(3)), MONTHS[e.group(1).lower()], int(e.group(2)))

    # Hemma: lottning
    bo = md_after("Ballots open:", text, published)
    bc = md_after("Ballots close:", text, published)
    if bo:
        info["ballot_open"], info["ballot_close"] = bo, bc
        # Tabellen: "Red\n✘\nDecember 22 (approx.)\nClosed"
        g = re.search(r"\n" + MEDLEMSNIVA + r"\n(?:[^\n]*\n){0,3}?" + MD_RE + r"([^\n]*)", text)
        if g:
            d = guess_year(MONTHS[g.group(1).lower()], int(g.group(2)), published)
            info["tier_result"] = uk_dt(d, parse_time(g.group(3)) or (10, 0))
        st = re.search(r"\n" + MEDLEMSNIVA + r"\n(?:[^\n]*\n){0,4}?(Open|Closed|Upcoming|Not open[^\n]*)\n", text, re.I)
        info["tier_status"] = st.group(1) if st else ""

    # Borta/cup: försäljningsfaser i tabellen "No. 1\n...\n35+\n18/12/2026\n10am"
    phases = []
    for p in re.finditer(r"No\.\s*(\d+)\n[^\n]*\n(\d+)\+([^\n]*)\n(\d{2})/(\d{2})/(\d{4})\n([^\n]+)", text):
        d = dt.date(int(p.group(6)), int(p.group(5)), int(p.group(4)))
        phases.append({"no": int(p.group(1)), "points": int(p.group(2)),
                       "sold_out": "sold out" in p.group(3).lower(),
                       "start": uk_dt(d, parse_time(p.group(7)))})
    # Extra faser i löptext: "phase 5 for all Members with 5+ away, which will open on Monday, December 21 at 1pm"
    for p in re.finditer(r"phase\s*(\d+)\s*for all Members with\s*(\d+)\+[^.]*?open on \w+,\s*" + MD_RE + r"\s*at\s*([\d:]+\s*[ap]m)", text, re.I):
        no = int(p.group(1))
        if not any(x["no"] == no for x in phases):
            d = guess_year(MONTHS[p.group(3).lower()], int(p.group(4)), published)
            phases.append({"no": no, "points": int(p.group(2)), "sold_out": False,
                           "start": uk_dt(d, parse_time(p.group(5)))})
    info["phases"] = sorted(phases, key=lambda x: x["no"])
    x = re.search(r"Away Ticket Exchange is now open to all Members with\s*(\d+)\+", text, re.I)
    if x:
        info["away_exchange_points"] = int(x.group(1))
    if re.search(r"Away Ticket Exchange (?:service )?is now closed", text, re.I):
        info["away_exchange_closed"] = True
    return info


def events_for(m):
    """Bygg kalenderhändelser (start i UK-tid) för en match."""
    ev = []
    t = m["title"]
    ko = m.get("kickoff")

    def add(key, start, title, desc, minutes=30, alarms=(0,)):
        ev.append({"key": f'{m["slug"]}:{key}', "start": start, "end": start + dt.timedelta(minutes=minutes),
                   "title": title, "desc": desc, "url": m["url"], "alarms": alarms})

    if m.get("embargo") and MEDLEM_SEDAN > m["embargo"]:
        return ev, f"{t}: köpspärr. Bara medlemmar från före {m['embargo']:%-d %b %Y} får köpa."

    if m["home"] and m.get("ballot_open"):
        add("open", m["ballot_open"], f"🎟 Lottning öppnar: {t}",
            f"Anmäl dig i lottningen (upp till 4 medlemmar i en grupp, alla i ditt Network). "
            f"Det spelar ingen roll när under fönstret du anmäler dig. Kortet måste gå igenom.\n{m['url']}",
            alarms=(0, -60, -1440))
        if m.get("ballot_close"):
            add("close", m["ballot_close"] - dt.timedelta(hours=3), f"⏰ Sista chansen, lottningen stänger om 3 h: {t}",
                f"Stänger {m['ballot_close'].astimezone(SE):%-d/%-m %H:%M} svensk tid.\n{m['url']}")
        # Ticket Exchange är bara öppet för den som var med i lottningen, så påminnelserna gäller
        # bara matcher där lottningen stängde efter att du blev medlem.
        could_enter = m.get("ballot_close") and m["ballot_close"].date() >= MEDLEM_SEDAN
        if m.get("tier_result") and could_enter:
            r = m["tier_result"]
            add("result", r, f"📬 Lottningsresultat ({MEDLEMSNIVA}, ungefär): {t}",
                f"Kolla Ballot Activity: {HUB}\nVann du inte öppnar Ticket Exchange för dig nu.")
            add("exch-open", r + dt.timedelta(hours=2), f"🔁 Ticket Exchange öppen (om du inte vann): {t}",
                f"Andrahandsbiljetter släpps löpande när säsongskortsinnehavare inte kan gå. Kolla ofta.\n{EXCHANGE}")
            if ko:
                # Extra kontroller när många släpper biljetter: veckan före och matchdagen.
                for n, delta, txt in [("x7", dt.timedelta(days=7), "en vecka kvar"),
                                      ("x3", dt.timedelta(days=3), "3 dagar kvar"),
                                      ("x1", dt.timedelta(days=1), "dagen före"),
                                      ("x0", dt.timedelta(hours=8), "matchdagen")]:
                    s = (ko - delta).astimezone(UK)
                    if s > r:
                        add(n, s, f"🔁 Kolla Ticket Exchange ({txt}): {t}",
                            f"Stänger 3 h före avspark ({(ko - dt.timedelta(hours=3)).astimezone(SE):%-d/%-m %H:%M} svensk tid).\n{EXCHANGE}",
                            minutes=15)
        return ev, None

    if m["phases"]:
        ok = [p for p in m["phases"] if p["points"] <= BORTAPOANG and not p["sold_out"]]
        for p in ok:
            add(f"phase{p['no']}", p["start"], f"🚌 Bortabiljetter säljs ({p['points']}+ poäng): {t}",
                f"Fas {p['no']} för medlemmar med {p['points']}+ bortapoäng. Först till kvarn.\n{EXCHANGE}",
                alarms=(0, -60))
        if not ok:
            open_ph = [p for p in m["phases"] if not p["sold_out"]]
            if open_ph and min(p["points"] for p in open_ph) > BORTAPOANG:
                lowest = min(p["points"] for p in open_ph)
                return ev, f"{t}: kräver minst {lowest} bortapoäng (du har {BORTAPOANG})."
            return ev, f"{t}: slutsålt för din poängnivå."
        ax = m.get("away_exchange_points")
        if ax is not None and ax <= BORTAPOANG and not m.get("away_exchange_closed"):
            add("away-exch", dt.datetime.now(UK).replace(second=0, microsecond=0) + dt.timedelta(minutes=5),
                f"🔁 Away Ticket Exchange öppen för dig: {t}", EXCHANGE)
    return ev, None


def ics_escape(s):
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def write_ics(events):
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//arsenal-biljetter//SE", "CALSCALE:GREGORIAN",
           "METHOD:PUBLISH", "X-WR-CALNAME:Arsenal biljetter", "X-WR-TIMEZONE:Europe/Stockholm",
           "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    for e in events:
        f = lambda d: d.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        uid = hashlib.sha1(e["key"].encode()).hexdigest()[:20] + "@arsenal-biljetter"
        out += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{f(e['start'] - dt.timedelta(days=60))}", f"DTSTART:{f(e['start'])}", f"DTEND:{f(e['end'])}",
                f"SUMMARY:{ics_escape(e['title'])}", f"DESCRIPTION:{ics_escape(e['desc'])}", f"URL:{e['url']}"]
        for a in e["alarms"]:
            out += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{ics_escape(e['title'])}",
                    f"TRIGGER:{'-' if a < 0 else ''}PT{abs(a)}M", "END:VALARM"]
        out.append("END:VEVENT")
    out.append("END:VCALENDAR")
    # Radbrytning enligt RFC 5545 (75 byte) behövs inte för Apple Kalender; CRLF räcker.
    ICS.write_text("\r\n".join(out) + "\r\n", encoding="utf-8")


def notify(title, text):
    if not shutil.which("osascript"):  # i molnet (GitHub Actions) finns inga Mac-notiser
        print(f"[notis] {title}: {text}")
        return
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'display notification "{esc(text)}" with title "{esc(title)}" sound name "Glass"'],
                   check=False)


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {"pages": {}, "seen_events": {}, "notified_soon": [], "notes": {}}


def main():
    listing = "--lista" in sys.argv
    state = load_state()
    now = dt.datetime.now(UK)
    cutoff = (now - dt.timedelta(days=DAGAR_BAKAT)).date().isoformat()

    # 1. Hitta biljettsidor i sitemapen (de nyaste ligger i del 1, ibland 2).
    pages = {}
    for part in (1, 2):
        xml = fetch(SITEMAP.format(part))
        for loc, mod in re.findall(r"<loc>([^<]*/ticket-information/[^<]*)</loc>\s*<lastmod>([^<]*)", xml):
            slug = loc.rsplit("/", 1)[-1]
            if mod[:10] < cutoff or "women" in slug:
                continue
            pages[slug] = mod

    # 2. Läs sidor som är nya eller ändrade (annars cache).
    matches = []
    for slug, mod in pages.items():
        cached = state["pages"].get(slug)
        if not cached or cached["lastmod"] != mod:
            try:
                text = page_text(fetch(f"https://www.arsenal.com/ticket-information/{slug}"))
            except Exception as ex:  # en trasig sida ska inte stoppa resten
                print("Kunde inte läsa", slug, ex, file=sys.stderr)
                if not cached:
                    continue
                text = cached["text"]
            cached = {"lastmod": mod, "text": text}
            state["pages"][slug] = cached
        published = dt.date.fromisoformat(mod[:10])
        try:
            m = parse_page(slug, cached["text"], published)
        except Exception as ex:
            print("Kunde inte tolka", slug, ex, file=sys.stderr)
            continue
        if not m.get("kickoff") or m["kickoff"] < now - dt.timedelta(hours=3):
            continue  # matchen är spelad (eller sidan saknar matchdatum)
        # Samma match kan ha flera sidor: behåll den senast uppdaterade.
        dup = next((x for x in matches if x["title"] == m["title"] and x["kickoff"].date() == m["kickoff"].date()), None)
        if dup:
            if pages[dup["slug"]] >= mod:
                continue
            matches.remove(dup)
        matches.append(m)

    # 3. Händelser och notiser.
    all_events, new_notes = [], []
    for m in sorted(matches, key=lambda x: x.get("kickoff") or now):
        evs, note = events_for(m)
        all_events += evs
        if note and state["notes"].get(m["slug"]) != note:
            new_notes.append(note)
            state["notes"][m["slug"]] = note

    for i, (start, title) in enumerate(TESTHANDELSER):
        st = start.replace(tzinfo=SE)
        all_events.append({"key": f"test{i}:{st.isoformat()}", "start": st, "end": st + dt.timedelta(minutes=15),
                           "title": title, "desc": "Testar att larmen når telefonen. Tas bort efter testet.",
                           "url": "https://www.arsenal.com/tickets", "alarms": (0, -15)})

    if listing:
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        for m in sorted(matches, key=lambda x: x.get("kickoff") or now):
            ko = m.get("kickoff")
            print(f"\n{m['title']}  ({ko.astimezone(SE):%a %-d %b %H:%M} sv tid)" if ko else f"\n{m['title']}")
            evs, note = events_for(m)
            if note:
                print("  ", note)
            for e in evs:
                print(f"   {e['start'].astimezone(SE):%a %-d %b %H:%M}  {e['title']}")
        return

    future = [e for e in all_events if e["end"] > now - dt.timedelta(days=1)]
    write_ics(future)

    first_run = "last_run" not in state
    if first_run:
        notify("Arsenal biljetter", f"Bevakningen är igång: {len([e for e in future if e['start'] > now])} kommande påminnelser.")
    # Ny händelse (t.ex. en ny lottning publicerad) -> notis direkt.
    for e in future:
        sig = f"{e['start'].isoformat()}|{e['title']}"
        if first_run:
            pass
        elif e["key"] not in state["seen_events"] and e["start"] > now:
            notify("Arsenal: nytt i kalendern", f"{e['start'].astimezone(SE):%-d/%-m %H:%M} – {e['title']}")
        elif state["seen_events"].get(e["key"]) not in (None, sig) and e["start"] > now:
            notify("Arsenal: tid ändrad", f"{e['start'].astimezone(SE):%-d/%-m %H:%M} – {e['title']}")
        state["seen_events"][e["key"]] = sig
        # Strax före start (körs var 30:e minut) -> notis även om kalendern inte är inlagd.
        if now <= e["start"] <= now + dt.timedelta(minutes=35) and e["key"] not in state["notified_soon"]:
            notify("Arsenal: dags snart", f"{e['start'].astimezone(SE):%H:%M} – {e['title']}")
            state["notified_soon"].append(e["key"])
    if not first_run:
        for n in new_notes:
            notify("Arsenal biljetter", n)

    state["notified_soon"] = state["notified_soon"][-500:]
    state["last_run"] = now.isoformat()
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
