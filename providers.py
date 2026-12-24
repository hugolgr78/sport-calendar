"""One fetch function per sport. All are free / keyless.

Signature: fetch_x(cfg, start: date, end: date, warn) -> list[Event]
Raise on total failure; call warn("msg") for partial problems.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests

from core import (APP_DIR, Event, all_day_event, get_json, get_text, norm,
                  parse_ics, parse_iso)

# =============================================================== F1 (Jolpica)
JOLPICA = "https://api.jolpi.ca/ergast/f1"
F1_SESSIONS = [
    ("FirstPractice", "Practice 1"), ("SecondPractice", "Practice 2"),
    ("ThirdPractice", "Practice 3"), ("SprintQualifying", "Sprint Qualifying"),
    ("SprintShootout", "Sprint Shootout"), ("Sprint", "Sprint"),
    ("Qualifying", "Qualifying"),
]


def fetch_f1(cfg, start, end, warn):
    events, errors, got = [], [], False
    today = date.today()
    for year in sorted({start.year, end.year, today.year, today.year + 1}):
        try:
            data = get_json(f"{JOLPICA}/{year}.json", {"limit": 100})
        except Exception as e:  # noqa: BLE001
            if year <= today.year:  # next season not being available yet is not an error
                errors.append(f"{year}: {e}")
            continue
        got = True
        for race in data["MRData"]["RaceTable"].get("Races", []):
            circuit = race.get("Circuit", {})
            loc = circuit.get("Location", {})
            sub = f"{circuit.get('circuitName', '')} · {loc.get('locality', '')}, {loc.get('country', '')}"
            sessions = [(label, race[key]) for key, label in F1_SESSIONS if key in race]
            sessions.append(("Race", {"date": race["date"], "time": race.get("time")}))
            rid = f"f1:{year}:{race.get('round')}"
            results = f"https://www.formula1.com/en/results/{year}/races"
            if not race.get("time"):  # schedule published without session times yet
                days = [date.fromisoformat(s["date"]) for _, s in sessions if s.get("date")]
                events.append(all_day_event("f1", race["raceName"], min(days), max(days),
                                            subtitle=f"{sub} · times TBC", uid=f"{rid}:weekend",
                                            url=results))
                continue
            for label, s in sessions:
                if not s.get("time"):
                    continue
                events.append(Event(
                    sport="f1", title=f"{race['raceName']} – {label}",
                    start=parse_iso(f"{s['date']}T{s['time']}"), subtitle=sub,
                    uid=f"{rid}:{label}", url=results,
                ))
    if not got:
        raise RuntimeError("; ".join(errors) or "no data")
    for e in errors:
        warn(e)
    return events


# =============================================================== Biathlon (IBU)
IBU = "https://biathlonresults.com/modules/sportapi/api"
IBU_SITE = "https://biathlonresults.com/"
IBU_RESULTS = "https://www.biathlonworld.com/results"
# The IBU API answers 401 unless an "apikey" header is sent. The key is public: the IBU website's
# own script assigns it (window.ApiKey) and sends it with every request, so we read it the same way.
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_IBU_KEY_RES = [  # tried in order, most specific first
    re.compile(r"api[_-]?key[\"']?\s*[:=]\s*[\"'](" + _UUID + r")[\"']", re.I),
    re.compile(r"ApiKey[\"']?\s*[:=]\s*[\"']([A-Za-z0-9_\-]{20,64})[\"']"),
    re.compile(r"api[_-]?key[^0-9a-fA-F]{0,40}(" + _UUID + ")", re.I),
]
_ibu_key: dict = {"key": None}
_IBU_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"),
    "Referer": IBU_SITE,
    "Accept-Language": "en-GB,en;q=0.9",
}
_JS_REF = re.compile(r"""(?:<script[^>]*\ssrc|<link[^>]*\shref)=["']?([^"'\s>]+\.js)""", re.I)


def _scan_for_key(text: str) -> str | None:
    for rx in _IBU_KEY_RES:
        m = rx.search(text)
        if m:
            return m.group(1)
    return None


def _ibu_find_key() -> str:
    """Read the public key from the IBU website's start page and scripts."""
    try:
        html = get_text(IBU_SITE, headers=_IBU_HEADERS)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"couldn't open biathlonresults.com ({e})") from e
    key = _scan_for_key(html)
    if key:
        return key
    try:
        (APP_DIR / "ibu_debug.html").write_text(html, "utf-8")
    except Exception:  # noqa: BLE001
        pass
    refs = list(dict.fromkeys(_JS_REF.findall(html)))
    refs.sort(key=lambda u: "app" not in u.rsplit("/", 1)[-1])  # the key sits in the app bundle

    def fetch(src):
        try:
            return src, get_text(urljoin(IBU_SITE, src), headers=_IBU_HEADERS), None
        except Exception as e:  # noqa: BLE001
            return src, None, e

    failed, mentions, scanned = [], [], 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        for src, js, err in ex.map(fetch, refs):
            if err is not None:
                failed.append(f"{src.rsplit('/', 1)[-1][:30]} ({err.__class__.__name__})")
                continue
            scanned += 1
            key = _scan_for_key(js)
            if key:
                return key
            i = js.lower().find("apikey")
            if i >= 0:
                mentions.append(f"{src.rsplit('/', 1)[-1][:34]}: ...{js[max(0, i - 25):i + 70]!r}")
    detail = [f"start page {len(html) // 1024} KB, scanned {scanned} of {len(refs)} scripts"]
    if failed:
        detail.append("couldn't load: " + ", ".join(failed[:4]))
    detail.append("'apikey' appears in: " + " | ".join(mentions[:2]) if mentions
                  else "no script mentions an API key at all (the site may deliver it differently now)")
    raise RuntimeError("couldn't find the IBU website's public API key (" + "; ".join(detail)[:1100]
                       + "). Paste one in Settings > Biathlon.")


def _ibu_get(cfg, path, params):
    """Call the IBU API. Key order: a key pasted in settings (or exported from the desktop app),
    else one read from the IBU website. If that key is refused (401) the key may have changed,
    so try reading a fresh one from the website once before giving up."""
    manual = (cfg.get("ibu_api_key") or "").strip()
    last_error = None
    for attempt in (0, 1):
        key = manual or _ibu_key["key"]
        if not key:
            key = _ibu_key["key"] = _ibu_find_key()
        try:
            return get_json(f"{IBU}/{path}", params,
                            headers={**_IBU_HEADERS, "apikey": key})
        except requests.HTTPError as e:
            last_error = e
            code = e.response.status_code if e.response is not None else None
            if code == 401 and attempt == 0:
                manual, _ibu_key["key"] = "", None  # stale key: look for a fresh one
                continue
            raise
    raise last_error


def _ibu_season(d: date) -> str:
    y = d.year if d.month >= 8 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def fetch_biathlon(cfg, start, end, warn):
    events, errors, got = [], [], False
    lo, hi = (start - timedelta(days=1)).isoformat(), (end + timedelta(days=1)).isoformat()
    for sid in sorted({_ibu_season(start), _ibu_season(end)}):
        try:
            stages = _ibu_get(cfg, "Events", {"SeasonId": sid, "Level": 1})
        except Exception as e:  # noqa: BLE001
            errors.append(f"season {sid}: {e}")
            continue
        got = True
        for st in stages:
            s_d, e_d = (st.get("StartDate") or "")[:10], (st.get("EndDate") or "")[:10]
            if not s_d or s_d > hi or (e_d or s_d) < lo:
                continue
            place = st.get("ShortDescription") or st.get("Description") or ""
            try:
                comps = _ibu_get(cfg, "Competitions", {"EventId": st["EventId"]})
            except Exception as e:  # noqa: BLE001
                warn(f"{place}: {e}")
                continue
            for c in comps:
                if not c.get("StartTime"):
                    continue
                events.append(Event(
                    sport="biathlon",
                    title=c.get("Description") or c.get("ShortDescription") or "Race",
                    start=parse_iso(c["StartTime"]),
                    subtitle=f"IBU World Cup · {place}",
                    uid=f"ibu:{c.get('RaceId')}", url=IBU_RESULTS,
                ))
    if not got:
        raise RuntimeError("; ".join(errors))
    for e in errors:
        warn(e)
    return events


# =============================================================== FIS (scrape)
FIS_SECTORS = {  # code -> (label, url slug)
    "AL": ("Alpine", "alpine-skiing"),
    "CC": ("Cross-Country", "cross-country"),
    "JP": ("Ski Jumping", "ski-jumping"),
    "NK": ("Nordic Combined", "nordic-combined"),
    "FS": ("Freestyle", "general"),  # moguls, aerials, ski cross, halfpipe, slopestyle, big air
    "SB": ("Snowboard", "general"),  # snowboard cross, parallel, halfpipe, slopestyle, big air
}
FIS_DETAILS = "https://www.fis-ski.com/DB/general/event-details.html"
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_RE = re.compile(
    r"^(\d{1,2})(?:\s*([A-Za-z]{3}))?(?:\s*-\s*(\d{1,2})\s*([A-Za-z]{3}))?"
    r"(?:\s+(\d{4}))?(?:\s+live)?$")
_OTHER_CAT = re.compile(r"\b(FIS|COC|ICOC|EC|NC|NJC|NAC|ENL|UNI|JWC|WJC|FEC|FESA|CIT|AWG|OWG|WCH|WSC)\b")
_DISC = {"DH": "Downhill", "SL": "Slalom", "GS": "Giant Slalom", "SG": "Super-G",
         "SX": "Ski Cross", "HP": "Halfpipe", "SS": "Slopestyle", "BA": "Big Air",
         "MO": "Moguls", "DM": "Dual Moguls", "AE": "Aerials",
         "SBX": "Snowboard Cross", "PGS": "Parallel GS", "PSL": "Parallel Slalom",
         "PAR": "Parallel"}
_HIDE_CODES = {"WC", "TRA", "QUA", ""}  # category markers that aren't disciplines


@dataclass
class FisWeekend:
    eid: str
    sector: str
    place: str
    first: date
    last: date
    subtitle: str
    nsa: str = ""


class _FisParser(HTMLParser):
    """Groups the text of every <a href=...eventid=N> by event id."""

    def __init__(self, key: str = "eventid"):
        super().__init__()
        self.groups: dict[str, list[str]] = {}
        self._eid, self._buf = None, []
        self._rx = re.compile(re.escape(key) + r"=(\d+)")

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            m = self._rx.search(dict(attrs).get("href") or "")
            self._eid, self._buf = (m.group(1) if m else None), []

    def handle_data(self, data):
        if self._eid:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._eid:
            text = " ".join(" ".join(self._buf).split())
            if text:
                self.groups.setdefault(self._eid, []).append(text)
            self._eid = None


class _TextTokens(HTMLParser):
    """All visible text nodes, in order."""

    def __init__(self):
        super().__init__()
        self.tokens: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        t = " ".join(data.split())
        if t and not self._skip:
            self.tokens.append(t)


def _fis_year(month: int, season_end: int) -> int:
    return season_end - 1 if month >= 7 else season_end


def parse_fis_calendar(html: str, sector: str, season_end: int) -> list[FisWeekend]:
    p = _FisParser()
    p.feed(html)
    out = []
    for eid, texts in p.groups.items():
        dm = next((m for t in texts if (m := _DATE_RE.match(t))), None)
        if not dm:
            continue
        has_wc = any(re.search(r"\bWC\b", t) for t in texts)
        if not has_wc and any(_OTHER_CAT.search(t) for t in texts):
            continue  # a different category (FIS Cup, Continental Cup, ...)
        d1, m1, d2, m2, yr = dm.groups()
        m2 = m2 or m1
        m1 = m1 or m2
        try:
            mon1, mon2 = _MONTHS[m1.lower()], _MONTHS[m2.lower()]
            if yr:  # printed year belongs to the end date
                y2 = int(yr)
                y1 = y2 if mon1 <= mon2 else y2 - 1
            else:
                y1, y2 = _fis_year(mon1, season_end), _fis_year(mon2, season_end)
            first, last = date(y1, mon1, int(d1)), date(y2, mon2, int(d2 or d1))
        except (KeyError, ValueError):
            continue

        title = next((t for t in texts if re.search(r"\bWC\b", t)), "")
        place = max((t for t in texts if title and title.startswith(t + " ") and t != title),
                    key=len, default="")
        if not place:  # most-repeated plain text is the venue name
            counts = {t: texts.count(t) for t in texts}
            place = next((t for t in texts if counts[t] >= 2 and re.search(r"[a-z]", t)
                          and not _DATE_RE.match(t) and not t.endswith(" live")), "")
        place = place or title or f"event {eid}"
        wc_texts = [t for t in texts if re.search(r"\bWC\b", t)]
        cat = min(wc_texts, key=len) if wc_texts else "WC"
        if cat == title and place and cat.startswith(place):
            cat = cat[len(place):].strip()
        toks = [t for t in re.split(r"[\s•]+", cat) if t not in _HIDE_CODES]
        parts = []
        for t in toks:
            m = re.fullmatch(r"(\d+)x(\w+)", t)
            parts.append(f"{m.group(1)}× {_DISC.get(m.group(2), m.group(2))}" if m
                         else _DISC.get(t, t))
        gender = next((t for t in reversed(texts) if re.fullmatch(r"[WM](?: [WM])?", t)), "")
        gender = {"W": "Women", "M": "Men", "W M": "Men & Women"}.get(gender, "")
        nsa = next((t for t in texts if re.fullmatch(r"[A-Z]{3}", t)), "")
        sub = " · ".join(x for x in (", ".join(parts), gender, nsa) if x)
        out.append(FisWeekend(eid, sector, place, first, last, sub, nsa))
    return out


def weekend_event(w: FisWeekend) -> Event:
    label = FIS_SECTORS[w.sector][0]
    return all_day_event("fis", f"{label} World Cup – {w.place}", w.first, w.last,
                         subtitle=w.subtitle, uid=f"fis:{w.sector}:{w.eid}")


_RACE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})(?:\s+(\d{4}))?[\s\x1f]+(\d{1,2}:\d{2})")
_TZ_BY_NSA = {
    "ITA": "Europe/Rome", "AUT": "Europe/Vienna", "SUI": "Europe/Zurich", "FRA": "Europe/Paris",
    "GER": "Europe/Berlin", "NOR": "Europe/Oslo", "SWE": "Europe/Stockholm",
    "FIN": "Europe/Helsinki", "SLO": "Europe/Ljubljana", "CZE": "Europe/Prague",
    "POL": "Europe/Warsaw", "SVK": "Europe/Bratislava", "AND": "Europe/Andorra",
    "LIE": "Europe/Vaduz", "ESP": "Europe/Madrid", "BUL": "Europe/Sofia",
    "ROU": "Europe/Bucharest", "CRO": "Europe/Zagreb", "SRB": "Europe/Belgrade",
    "HUN": "Europe/Budapest", "EST": "Europe/Tallinn", "LAT": "Europe/Riga",
    "LTU": "Europe/Vilnius", "GBR": "Europe/London", "JPN": "Asia/Tokyo", "KOR": "Asia/Seoul",
    "CHN": "Asia/Shanghai", "KAZ": "Asia/Almaty", "NZL": "Pacific/Auckland",
    "AUS": "Australia/Sydney", "CHI": "America/Santiago",
    "ARG": "America/Argentina/Buenos_Aires", "CAN": "America/Toronto", "USA": "America/New_York",
    "GEO": "Asia/Tbilisi", "TUR": "Europe/Istanbul",
}
_TZ_BY_PLACE = {  # North America spans several zones, so look at the venue first
    "beaver creek": "America/Denver", "aspen": "America/Denver", "vail": "America/Denver",
    "copper": "America/Denver", "steamboat": "America/Denver", "park city": "America/Denver",
    "mammoth": "America/Los_Angeles", "palisades": "America/Los_Angeles",
    "lake louise": "America/Edmonton", "killington": "America/New_York",
    "lake placid": "America/New_York", "tremblant": "America/Toronto",
    "deer valley": "America/Denver", "winter park": "America/Denver",
    "sun valley": "America/Denver", "calgary": "America/Edmonton",
}


def _venue_tz(place: str, nsa: str):
    low = place.lower()
    name = next((z for k, z in _TZ_BY_PLACE.items() if k in low), None) or _TZ_BY_NSA.get(nsa)
    try:
        return ZoneInfo(name) if name else None
    except Exception:  # noqa: BLE001
        return None


def _race_event(w: FisWeekend, tz, label, day, hh, mm, name, gender, key, url="") -> Event:
    who = {"W": "Women's ", "M": "Men's "}.get(gender, "")
    if tz is not None:
        start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz).astimezone(timezone.utc)
        note = ""
    else:  # unknown venue timezone: show the raw time, flagged
        start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=timezone.utc)
        note = f"{hh:02d}:{mm:02d} local"
    return Event(sport="fis", title=f"{w.place}: {who}{name}", start=start,
                 subtitle=f"{label} World Cup · {w.place}", time_text=note,
                 uid=f"fis:{w.sector}:{w.eid}:{key}", url=url)


def parse_fis_details(html: str, w: FisWeekend) -> list[Event]:
    """World Cup races from an event-details page.

    Every race row is a group of links sharing a raceid:
      'D P C C', '20 Feb 2026 09:30', codex, event, 'event CAT W', 'CAT', 'W', ...
    Rows whose category isn't World Cup (training, FIS races, ...) are dropped.
    FIS lists venue-local start times; they are converted to GMT from the venue's country/place.
    """
    label, tz = FIS_SECTORS[w.sector][0], _venue_tz(w.place, w.nsa)
    p = _FisParser("raceid")
    p.feed(html)
    out, seen = [], set()
    for rid, texts in p.groups.items():
        m = _RACE_RE.search(" ".join(texts))
        # the cell holding the start time; the event name follows (after an optional codex number)
        it = next((i for i, t in enumerate(texts) if re.search(r"\d{1,2}:\d{2}", t)), None)
        if not m or it is None:
            continue
        j = it + 1
        if j < len(texts) and re.fullmatch(r"\d{3,6}", texts[j]):
            j += 1  # codex
        if j >= len(texts) or texts[j] in ("W", "M"):
            continue
        name = texts[j]
        gender = next((t for t in texts[j + 1:] if t in ("W", "M")), "")
        cat = ""
        if gender:
            gi = texts.index(gender, j + 1)
            if gi - 1 > j and re.fullmatch(r"[A-Za-z0-9 •]{2,14}", texts[gi - 1]):
                cat = texts[gi - 1]
        if cat and (not re.search(r"\bWC\b", cat) or re.search(r"\bTRA\b", cat)):
            continue  # not a World Cup race, or a training session
        if re.search(r"train|trial", name, re.I):
            continue
        try:
            mon = _MONTHS[m.group(2).lower()]
            # the page may omit the year: take it from the weekend's own dates
            year = int(m.group(3)) if m.group(3) else (
                w.last.year if mon == w.last.month else w.first.year)
            day = date(year, mon, int(m.group(1)))
            hh, mm = map(int, m.group(4).split(":"))
        except (KeyError, ValueError):
            continue
        if rid in seen:
            continue
        seen.add(rid)
        link = f"https://www.fis-ski.com/DB/general/results.html?sectorcode={w.sector}&raceid={rid}"
        # two-run races (GS, SL...) list "1st 09:30 ... 2nd 12:30": one event per run
        runs = {}
        for n, h, mi in re.findall(r"\b(\d)(?:st|nd|rd|th)\s+(\d{1,2}):(\d{2})",
                                  " ".join(texts[j + 1:])):
            runs.setdefault(int(n), (int(h), int(mi)))
        if len(runs) >= 2:
            for n, (h, mi) in sorted(runs.items()):
                out.append(_race_event(w, tz, label, day, h, mi, f"{name} – Run {n}", gender,
                                       f"{rid}:{n}", link))
        else:
            out.append(_race_event(w, tz, label, day, hh, mm, name, gender, rid, link))
    if out or p.groups:
        return out
    # fallback for a page without raceid links: scan the plain text (can't see categories)
    tp = _TextTokens()
    tp.feed(html)
    text = "\x1f".join(tp.tokens)
    for m in _RACE_RE.finditer(text):
        rest = [t.strip() for t in text[m.end():m.end() + 500].split("\x1f") if t.strip()]
        if not rest:
            continue
        j = 1 if rest[0].isdigit() and len(rest) > 1 else 0
        name, near = rest[j], rest[j + 1:j + 7]
        if "TRA" in near or re.search(r"train|trial", name, re.I):
            continue
        gender = next((x for x in near if x in ("W", "M")), "")
        try:
            day = date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
            hh, mm = map(int, m.group(4).split(":"))
        except (KeyError, ValueError):
            continue
        out.append(_race_event(w, tz, label, day, hh, mm, name, gender,
                               f"{day}:{m.group(4)}:{name}:{gender}"))
    return out


def _fis_params(sector: str, season_end: int) -> dict:
    # seasonmonth=X-<season> means "whole season" (default is the current month only)
    return {"eventselection": "", "place": "", "sectorcode": sector,
            "seasoncode": season_end, "categorycode": "WC", "disciplinecode": "",
            "gendercode": "", "racedate": "", "racecodex": "", "nationcode": "",
            "seasonmonth": f"X-{season_end}", "saveselection": "-1", "seasonselection": ""}


def fetch_fis(cfg, start, end, warn):
    today = date.today()
    season_end = today.year + 1 if today.month >= 7 else today.year
    events, errors, got = [], [], False
    for sector in cfg["fis"]["sectors"]:
        if sector not in FIS_SECTORS:
            continue
        label, slug = FIS_SECTORS[sector]
        try:
            html = get_text(f"https://www.fis-ski.com/DB/{slug}/calendar-results.html",
                            _fis_params(sector, season_end))
            weekends = parse_fis_calendar(html, sector, season_end)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{label}: {e}")
            continue
        got = True
        if not weekends:
            try:
                (APP_DIR / f"fis_debug_{sector}.html").write_text(html, "utf-8")
            except Exception:  # noqa: BLE001
                pass
            sample = _FisParser()
            sample.feed(html)
            first = list(sample.groups.items())[:2]
            warn(f"{label}: loaded {len(html) // 1024} KB but found no World Cup rows "
                 f"({html.count('eventid=')} event links). Saved to "
                 f"{APP_DIR / f'fis_debug_{sector}.html'}. First rows seen: {first}"[:700])
            continue

        near = [w for w in weekends if w.last >= start and w.first <= end]

        def details(w):
            try:
                html = get_text(FIS_DETAILS, {"sectorcode": w.sector, "eventid": w.eid,
                                              "seasoncode": season_end})
                return w, parse_fis_details(html, w)
            except Exception as e:  # noqa: BLE001
                return w, e

        detailed: dict[str, list[Event]] = {}
        empty = []
        with ThreadPoolExecutor(max_workers=5) as ex:
            for w, res in ex.map(details, near):
                if isinstance(res, Exception):
                    warn(f"{label} {w.place}: race list unavailable ({res})")
                elif res:
                    detailed[w.eid] = res
                else:
                    empty.append(w)
        if empty:
            w = empty[0]
            try:
                page = get_text(FIS_DETAILS, {"sectorcode": w.sector, "eventid": w.eid,
                                              "seasoncode": season_end})
                (APP_DIR / "fis_detail_debug.html").write_text(page, "utf-8")
                g = _FisParser("raceid")
                g.feed(page)
                warn(f"{label}: no World Cup races read for {len(empty)} weekend(s) (e.g. {w.place}); "
                     f"{len(g.groups)} race rows seen, first: {list(g.groups.items())[:2]}. "
                     f"Saved fis_detail_debug.html"[:700])
            except Exception:  # noqa: BLE001
                pass
        for w in weekends:
            events += detailed.get(w.eid, [])
    if not got and errors:
        raise RuntimeError("; ".join(errors))
    for e in errors:
        warn(e)
    return events


# =============================================================== ESPN (football + tennis)
ESPN = "https://site.api.espn.com/apis/site/v2/sports"

FOOTBALL_COMPETITIONS = {
    "eng.1": "Premier League", "eng.2": "Championship", "eng.3": "League One",
    "eng.4": "League Two", "eng.fa": "FA Cup",
    "eng.league_cup": "EFL Cup", "esp.1": "La Liga", "esp.copa_del_rey": "Copa del Rey",
    "ger.1": "Bundesliga", "ger.dfb_pokal": "DFB-Pokal", "ita.1": "Serie A",
    "ita.coppa_italia": "Coppa Italia", "fra.1": "Ligue 1",
    "fra.coupe_de_france": "Coupe de France", "ned.1": "Eredivisie",
    "por.1": "Primeira Liga", "sco.1": "Scottish Premiership", "usa.1": "MLS",
    "uefa.champions": "Champions League", "uefa.europa": "Europa League",
    "uefa.europa.conf": "Conference League", "uefa.euro": "European Championship (Euros)",
    "fifa.world": "World Cup",
    "fifa.friendly": "Int'l Friendlies",
}


def _months(start: date, end: date) -> list[str]:
    y, m, out = start.year, start.month, []
    while (y, m) <= (end.year, end.month):
        out.append(f"{y}{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def espn_events(path: str, start: date, end: date, fallback_days: int = 10,
                weekly: bool = False) -> list[dict]:
    """Scoreboard events for [start, end].

    ESPN rejects YYYYMMDD-YYYYMMDD ranges (HTTP 400) but accepts a single day
    (YYYYMMDD) or a whole month (YYYYMM). Try months first; if that is also
    rejected, fall back to one request per day for the next few days (and, with
    weekly=True, one per week after that so tournament weeks further out appear).
    """
    url = f"{ESPN}/{path}/scoreboard"
    try:
        out = []
        for ym in _months(start, end):
            out += get_json(url, {"dates": ym, "limit": 1000}).get("events", [])
        return out
    except Exception as first_error:  # noqa: BLE001
        today = date.today()
        days = [today + timedelta(n) for n in range(fallback_days)]
        if weekly:
            d = today + timedelta(days=fallback_days)
            while d <= end:
                days.append(d)
                d += timedelta(days=7)

        def one(day):
            try:
                return get_json(url, {"dates": f"{day:%Y%m%d}"}).get("events", [])
            except Exception:  # noqa: BLE001
                return None

        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(one, days))
        if all(r is None for r in results):
            raise first_error
        return [e for r in results if r for e in r]


def _espn_link(obj: dict, fallback: str) -> str:
    """Match/summary page from an ESPN event's links, else a sensible fallback."""
    links = obj.get("links") or []
    for l in links:
        if "summary" in (l.get("rel") or []) and l.get("href"):
            return l["href"]
    return next((l["href"] for l in links if l.get("href")), fallback)


_TENNIS_TYPE = {"men's singles": 1, "women's singles": 2, "men's doubles": 3,
                "women's doubles": 4, "mixed doubles": 5}


def _tennis_url(ev_id, day: date, group: str | None, tour: str) -> str:
    """ESPN tournament page opened on the match's day (date is the GMT day shown in the app)."""
    if not ev_id:
        return f"https://www.espn.com/tennis/scoreboard/_/date/{day:%Y%m%d}"
    ctype = _TENNIS_TYPE.get((group or "").lower(), 2 if tour == "wta" else 1)
    return (f"https://www.espn.com/tennis/scoreboard/tournament/_/eventId/{ev_id}"
            f"/competitionType/{ctype}/date/{day:%Y%m%d}")


def _state(status: dict) -> str:
    return {"in": "live", "post": "final"}.get(status.get("type", {}).get("state"), "scheduled")


def list_football_teams(slugs, warn=lambda m: None) -> dict:
    """{team_id: name} across the given competitions."""
    def one(slug):
        try:
            data = get_json(f"{ESPN}/soccer/{slug}/teams", {"limit": 200})
            return [t["team"] for t in data["sports"][0]["leagues"][0]["teams"]]
        except Exception as e:  # noqa: BLE001
            warn(f"{slug}: {e}")
            return []
    teams = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for lst in ex.map(one, slugs):
            for t in lst:
                teams[str(t["id"])] = t.get("displayName") or t.get("name", "?")
    return teams


def _score_text(v) -> str:
    """Scoreboards give '2'; team schedules give {'value': 2.0, 'displayValue': '2'}."""
    if isinstance(v, dict):
        shown = v.get("displayValue")
        return str(shown if shown is not None else v.get("value", ""))
    return "" if v is None else str(v)


def _competition_name(ev: dict, comp: dict) -> str:
    for src in (ev.get("league"), comp.get("league")):
        if isinstance(src, dict) and (src.get("name") or src.get("abbreviation")):
            return src.get("name") or src["abbreviation"]
    return (ev.get("leagueName") or comp.get("leagueName")
            or (ev.get("seasonType") or {}).get("name") or "")


def _football_event(ev: dict, comp_name: str = "") -> Event | None:
    """One ESPN soccer event (scoreboard or team-schedule shape) -> Event."""
    comp = (ev.get("competitions") or [{}])[0]
    cs = comp.get("competitors") or []
    when = ev.get("date") or comp.get("date")
    if len(cs) < 2 or not when:
        return None
    home = next((c for c in cs if c.get("homeAway") == "home"), cs[0])
    away = next((c for c in cs if c is not home), {})

    def name(c):
        t = c.get("team") or {}
        return t.get("displayName") or t.get("name") or "?"

    status = comp.get("status") or ev.get("status") or {}
    state = _state(status)
    detail = ""
    if state != "scheduled":
        detail = f"{_score_text(home.get('score'))} - {_score_text(away.get('score'))}"
        short = (status.get("type") or {}).get("shortDetail", "")
        detail += f" · {short}" if short else ""
    elif (status.get("type") or {}).get("name") == "STATUS_POSTPONED":
        detail = "Postponed"
    venue = (comp.get("venue") or {}).get("fullName", "")
    comp_name = comp_name or _competition_name(ev, comp)
    return Event(
        sport="football", title=f"{name(home)} vs {name(away)}", start=parse_iso(when),
        subtitle=" · ".join(x for x in (comp_name, venue) if x),
        status=state, detail=detail, uid=f"fb:{ev.get('id')}",
        url=_espn_link(ev, f"https://www.espn.com/soccer/match/_/gameId/{ev.get('id')}"))


def _season_start(d: date) -> int:
    return d.year if d.month >= 7 else d.year - 1


def _football_scan(teams, slugs, start, end, warn) -> tuple[dict, set]:
    """Fallback: scan competition scoreboards and keep matches involving these teams.
    Returns (events, ids of the teams that were found)."""
    ids = {str(t["id"]) for t in teams}
    by_name = {norm(t["name"]): str(t["id"]) for t in teams}

    def one(slug):
        try:
            return slug, espn_events(f"soccer/{slug}", start, end)
        except Exception as e:  # noqa: BLE001
            return slug, e

    found, matched, errors = {}, set(), []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for slug, res in ex.map(one, slugs):
            if isinstance(res, Exception):
                errors.append(f"{slug}: {res}")
                continue
            for ev in res:
                cs = ((ev.get("competitions") or [{}])[0]).get("competitors") or []
                hit = set()
                for c in cs:
                    team = c.get("team") or {}
                    tid = str(team.get("id"))
                    if tid in ids:
                        hit.add(tid)
                    elif norm(team.get("displayName", "")) in by_name:
                        hit.add(by_name[norm(team["displayName"])])
                if hit:
                    e = _football_event(ev, FOOTBALL_COMPETITIONS.get(slug, slug))
                    if e:
                        found[e.uid] = e
                        matched |= hit
    for e in errors[:3]:
        warn(f"competition scan: {e}")
    return found, matched


def fetch_football(cfg, start, end, warn):
    """Every game of every followed team, in any competition, from ESPN's team-schedule feed
    (soccer/all/...), so there's no need to pick competitions. 'fixture=true' adds upcoming
    matches, and 'season=' adds the full season calendar."""
    teams = cfg["football"]["teams"]
    if not teams:
        return []
    today = date.today()
    seasons = sorted({_season_start(start), _season_start(end), _season_start(today)})
    variants = [{}, {"fixture": "true"}] + [{"season": s} for s in seasons]
    jobs = [(t, v) for t in teams for v in variants]

    def run(job):
        t, v = job
        try:
            data = get_json(f"{ESPN}/soccer/all/teams/{t['id']}/schedule", v or None)
            return t, data.get("events") or [], None
        except Exception as e:  # noqa: BLE001
            return t, [], e

    events: dict[str, Event] = {}
    got: dict[str, int] = {}
    errors = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for t, evs, err in ex.map(run, jobs):
            if err is not None:
                errors.append(f"{t['name']}: {err}")
                continue
            for ev in evs:
                e = _football_event(ev)
                if e is None:
                    continue
                old = events.get(e.uid)
                if old is not None and old.status != "scheduled" and e.status == "scheduled":
                    continue  # keep the copy that already has a score/live state
                events[e.uid] = e
                got[str(t["id"])] = got.get(str(t["id"]), 0) + 1

    missing = [t for t in teams if not got.get(str(t["id"]))]
    if missing:  # team feed gave nothing for these teams: scan competitions instead
        extra, matched = _football_scan(missing, cfg["football"]["competitions"], start, end, warn)
        events.update(extra)
        still = [t["name"] for t in missing if str(t["id"]) not in matched]
        if still:
            warn("No games found for: " + ", ".join(still)
                 + (f" ({errors[0]})" if errors else ""))
    if not events and errors and len(errors) == len(jobs):
        raise RuntimeError(errors[0])
    return list(events.values())


def search_football_teams(query: str, warn=lambda m: None) -> dict:
    """Look a team up on ESPN by name -> {team_id: name} (any league, any country)."""
    data = get_json("https://site.web.api.espn.com/apis/search/v2", {"query": query, "limit": 20})
    found = {}

    def walk(o):
        if isinstance(o, dict):
            yield o
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)

    for d in walk(data):
        m = re.match(r"s:600~(?:l:\d+~)?t:(\d+)$", str(d.get("uid", "")))  # soccer team uid
        title = d.get("displayName") or d.get("name")
        if m and title:
            found[m.group(1)] = title
    return found


def _tennis_names(competitor: dict) -> list[str]:
    ath = competitor.get("athlete")
    if ath:
        return [ath.get("displayName") or ath.get("fullName") or ""]
    roster = competitor.get("roster") or {}
    athletes = roster.get("athletes") or competitor.get("athletes") or []
    if athletes:
        return [a.get("displayName") or a.get("fullName") or "" for a in athletes]
    return [competitor.get("team", {}).get("displayName", "")]


def _name_matches(query: str, name: str) -> bool:
    """Forgiving player match: ignores case, accents and hyphens, accepts any part of the name
    ("aliassime", "Auger Aliassime", "augeraliassime") and tolerates a small typo in longer words."""
    q, n = norm(query).split(), norm(name)
    if not q:
        return False
    words, squashed = n.split(), n.replace(" ", "")

    def ok(tok: str) -> bool:
        if tok in n or tok in squashed:
            return True
        return len(tok) >= 5 and any(SequenceMatcher(None, tok, w).ratio() >= 0.82 for w in words)

    return all(ok(t) for t in q)


def fetch_tennis(cfg, start, end, warn):
    tc = cfg["tennis"]
    players = tc["players"]
    if not players and not tc["show_tournaments"]:
        return []

    def one(tour):
        try:
            return tour, espn_events(f"tennis/{tour}", start, end, fallback_days=14, weekly=True)
        except Exception as e:  # noqa: BLE001
            return tour, e

    events, errors, seen_ids = [], [], set()
    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(one, tc["tours"]))
    for tour, res in results:
        if isinstance(res, Exception):
            errors.append(f"{tour.upper()}: {res}")
            continue
        for ev in res:
            tname = ev.get("name") or ev.get("shortName") or "Tournament"
            if tc["show_tournaments"] and ev.get("date") and ("t", tour, ev.get("id")) not in seen_ids:
                seen_ids.add(("t", tour, ev.get("id")))
                first = parse_iso(ev["date"]).date()
                last = parse_iso(ev["endDate"]).date() if ev.get("endDate") else first
                events.append(all_day_event(
                    "tennis", tname, first, max(first, last),
                    subtitle=f"{tour.upper()} tournament", uid=f"tn:{tour}:{ev.get('id')}",
                    url=_tennis_url(ev.get("id"), first, None, tour)))
            comps = [(None, c) for c in ev.get("competitions", [])]
            for g in ev.get("groupings", []):
                gname = (g.get("grouping") or {}).get("displayName")
                comps += [(gname, c) for c in g.get("competitions", [])]
            for gname, c in comps:
                cs = c.get("competitors", [])
                sides = [" / ".join(n for n in _tennis_names(x) if n) for x in cs]
                if len(cs) < 2 or not any(_name_matches(p, s) for p in players for s in sides):
                    continue
                when = c.get("date") or c.get("startDate")
                uid = f"tn:{tour}:{c.get('id')}"
                if not when or uid in seen_ids:
                    continue
                seen_ids.add(uid)
                status = c.get("status", {})
                state = _state(status)
                detail = ""
                if state != "scheduled":
                    try:
                        a, b = ([int(ls["value"]) for ls in x.get("linescores", [])] for x in cs[:2])
                        detail = " ".join(f"{p}-{q}" for p, q in zip(a, b))
                    except Exception:  # noqa: BLE001
                        detail = status.get("type", {}).get("shortDetail", "")
                rnd = (c.get("round") or {}).get("displayName", "")
                events.append(Event(
                    sport="tennis", title=f"{sides[0]} vs {sides[1]}", start=parse_iso(when),
                    subtitle=" · ".join(x for x in (tour.upper(), tname, gname, rnd) if x),
                    status=state, detail=detail, uid=uid,
                    url=_tennis_url(ev.get("id"), parse_iso(when).date(), gname, tour),
                ))
    if tc["tours"] and len(errors) == len(tc["tours"]):
        raise RuntimeError("; ".join(errors))
    for e in errors:
        warn(e)
    return events


# =============================================================== Freeride World Tour
# Published calendar (FWT announcement, 29 Oct 2026). Event days are chosen inside the
# weather window, so the dates shown are the *target* dates. For live updates, paste the
# ICS link from fis-ski.com > Freeride > Calendar & Results into Settings > Feeds.
FWT_CALENDAR = {
    2027: [  # label, name, place, country, target start, target end, window end
        ("Stop 1", "Baqueira Beret Pro by Occident", "Baqueira Beret", "Spain",
         date(2027, 1, 16), date(2027, 1, 17), date(2027, 1, 21)),
        ("Stop 2", "Val Thorens Pro", "Val Thorens", "France",
         date(2027, 1, 25), date(2027, 1, 26), date(2027, 1, 30)),
        ("Stop 3", "Georgia Pro", "Mestia", "Georgia",
         date(2027, 2, 20), date(2027, 2, 21), date(2027, 2, 26)),
        ("Stop 4 · The Cut", "Fieberbrunn Pro", "Fieberbrunn", "Austria",
         date(2027, 3, 3), date(2027, 3, 9), date(2027, 3, 9)),
        ("Finals 1", "YETI Snowbird Pro by Stifel", "Snowbird", "USA",
         date(2027, 3, 16), date(2027, 3, 17), date(2027, 3, 22)),
        ("Finals 2", "YETI Xtreme Verbier by Honda", "Verbier", "Switzerland",
         date(2027, 3, 27), date(2027, 3, 28), date(2027, 4, 4)),
    ],
}


def fetch_freeride(cfg, start, end, warn):
    events = []
    for year, stops in FWT_CALENDAR.items():
        for label, name, place, country, t0, t1, w1 in stops:
            window = "" if w1 == t1 else f" · weather window to {w1:%d %b}"
            events.append(all_day_event(
                "freeride", name, t0, t1,
                subtitle=f"{label} · {place}, {country} · target dates{window}",
                uid=f"fwt:{year}:{label}",
                url="https://www.fis-ski.com/DB/freeride/calendar-results.html"))
    return events


# =============================================================== Custom ICS feeds
def fetch_ics(cfg, start, end, warn):
    events = []
    for f in cfg.get("ics_feeds", []):
        url = f["url"].strip().replace("webcal://", "https://")
        try:
            events += parse_ics(get_text(url), f.get("name", ""))
        except Exception as e:  # noqa: BLE001
            warn(f"{f.get('name') or url}: {e}")
    return events


PROVIDERS = {
    "football": fetch_football,
    "f1": fetch_f1,
    "fis": fetch_fis,
    "biathlon": fetch_biathlon,
    "tennis": fetch_tennis,
    "freeride": fetch_freeride,
    "custom": fetch_ics,
}
