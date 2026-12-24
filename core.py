"""Shared pieces: Event model, config, cache, HTTP helpers, ICS parser."""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

APP_DIR = Path(os.environ.get("SPORTCAL_HOME") or Path.home() / ".sportcal")
APP_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = APP_DIR / "config.json"
CACHE_PATH = APP_DIR / "cache.json"

# key -> (label, colour)
SPORTS = {
    "football": ("Football", "#2e9e5b"),
    "f1": ("F1", "#e10600"),
    "fis": ("FIS World Cup", "#2f7fd1"),
    "biathlon": ("Biathlon", "#8e5bd6"),
    "tennis": ("Tennis", "#c99a10"),
    "freeride": ("Freeride World Tour", "#14b8a6"),
    "custom": ("Custom feeds", "#7a869a"),
}

DEFAULT_CONFIG = {
    "sports": {k: True for k in SPORTS},
    "range_days": 7,
    "football": {
        "teams": [],  # [{"id": "359", "name": "Arsenal"}]
        "competitions": [
            "eng.1", "eng.3", "eng.4", "eng.fa", "eng.league_cup", "esp.1", "ger.1", "ita.1",
            "fra.1", "uefa.champions", "uefa.europa", "uefa.europa.conf", "uefa.euro",
        ],
    },
    "tennis": {
        "players": [],  # ["Novak Djokovic", "sinner"]
        "tours": ["atp", "wta"],
        "show_tournaments": False,
    },
    "fis": {"sectors": ["AL"]},
    "ics_feeds": [],  # [{"name": "FIS Biathlon", "url": "https://..."}]
    "ibu_api_key": "",  # optional override; normally read from biathlonresults.com
    "view": "month",
    "timezone": "UTC",         # see TIMEZONES
    "keep_running": True,      # closing the window hides it to the system tray
    "tray_hint_shown": False,
    "mini_geometry": "",
    "notify": {
        "enabled": True,
        "lead": 10,          # minutes before the start (0 = only at the start)
        "at_start": True,    # also notify when it starts
        "sports": {k: True for k in SPORTS},
    },
    "_version": 4,
}


# ---------------------------------------------------------------- display timezone
# Choices for Settings > General: (label, IANA name). "UTC" shows as GMT; "system" = this computer.
TIMEZONES = [
    ("GMT (UTC)", "UTC"),
    ("This computer's timezone", "system"),
    ("UK - London", "Europe/London"),
    ("Central Europe - Paris, Berlin, Rome", "Europe/Paris"),
    ("Eastern Europe - Athens, Helsinki", "Europe/Helsinki"),
    ("Moscow", "Europe/Moscow"),
    ("Dubai", "Asia/Dubai"),
    ("India", "Asia/Kolkata"),
    ("Singapore / Perth", "Asia/Singapore"),
    ("China", "Asia/Shanghai"),
    ("Japan / Korea", "Asia/Tokyo"),
    ("Sydney / Melbourne", "Australia/Sydney"),
    ("New Zealand", "Pacific/Auckland"),
    ("Brazil - Sao Paulo", "America/Sao_Paulo"),
    ("US / Canada Eastern", "America/New_York"),
    ("US / Canada Central", "America/Chicago"),
    ("US / Canada Mountain", "America/Denver"),
    ("US / Canada Pacific", "America/Los_Angeles"),
]
_display: dict = {"name": "UTC", "tz": timezone.utc}


def set_display_tz(name: str) -> None:
    """Choose the timezone every time in the app is shown in."""
    if name in ("UTC", "GMT", ""):
        tz, name = timezone.utc, "UTC"
    elif name == "system":
        tz = datetime.now().astimezone().tzinfo
    else:
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(name)
        except Exception:  # noqa: BLE001
            tz, name = timezone.utc, "UTC"
    _display["name"], _display["tz"] = name, tz


def display_tz():
    return _display["tz"]


def to_display(dt: datetime) -> datetime:
    return dt.astimezone(_display["tz"])


def today() -> date:
    """Today's date in the chosen display timezone."""
    return datetime.now(_display["tz"]).date()


def tz_label(dt: datetime | None = None) -> str:
    """Short name of the display timezone at a moment in time: GMT, CET, BST, UTC+01:00..."""
    name = _display["name"]
    if name == "UTC":
        return "GMT"
    local = (dt or datetime.now(timezone.utc)).astimezone(_display["tz"])
    if name == "system":
        off = local.utcoffset() or timedelta(0)
        mins = int(off.total_seconds() // 60)
        sign = "+" if mins >= 0 else "-"
        return f"UTC{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
    return local.tzname() or name


# ---------------------------------------------------------------- model
@dataclass
class Event:
    sport: str
    title: str
    start: datetime                  # timezone-aware
    end: datetime | None = None      # for all-day events: last day (inclusive)
    all_day: bool = False
    subtitle: str = ""
    status: str = "scheduled"        # scheduled | live | final
    detail: str = ""                 # score / clock / note
    uid: str = ""
    time_text: str = ""              # overrides the displayed time (e.g. "09:30 venue time")
    url: str = ""                    # where to see results / details

    def days(self) -> list[date]:
        if not self.all_day:  # timed: the day in the chosen display timezone
            return [self.start.astimezone(_display["tz"]).date()]
        first = self.start.astimezone(timezone.utc).date()  # all-day: stored as a plain date
        if self.end is None:
            return [first]
        last = max(self.end.astimezone(timezone.utc).date(), first)
        return [first + timedelta(n) for n in range((last - first).days + 1)]

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["start"] = self.start.isoformat()
        d["end"] = self.end.isoformat() if self.end else None
        return d

    @staticmethod
    def from_dict(d: dict) -> "Event":
        d = dict(d)
        d["start"] = datetime.fromisoformat(d["start"])
        d["end"] = datetime.fromisoformat(d["end"]) if d.get("end") else None
        return Event(**d)


def parse_iso(s: str) -> datetime:
    """ISO-8601 string -> aware UTC/GMT datetime (naive input is taken as UTC)."""
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def all_day_event(sport: str, title: str, first: date, last: date, **kw) -> Event:
    mid = lambda d: datetime(d.year, d.month, d.day, tzinfo=timezone.utc)  # noqa: E731
    return Event(sport=sport, title=title, start=mid(first), end=mid(last), all_day=True, **kw)


def norm(s: str) -> str:
    """Lowercase, strip accents and punctuation: 'Atlético  Madrid' -> 'atletico madrid'."""
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


# ---------------------------------------------------------------- config / cache
def _merge(default, user):
    out = copy.deepcopy(default)
    for k, v in (user or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict:
    try:
        raw = json.loads(CONFIG_PATH.read_text("utf-8"))
    except Exception:
        return copy.deepcopy(DEFAULT_CONFIG)
    cfg = _merge(DEFAULT_CONFIG, raw)
    if raw.get("_version", 1) < 3:  # v3: only Alpine on by default, other FIS disciplines opt-in
        cfg["fis"]["sectors"] = ["AL"]
        cfg["_version"] = 3
        save_config(cfg)
    if raw.get("_version", 1) < 4:  # v4: League One, League Two and the Euros added
        for slug in ("eng.3", "eng.4", "uefa.euro"):
            if slug not in cfg["football"]["competitions"]:
                cfg["football"]["competitions"].append(slug)
        cfg["_version"] = 4
        save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), "utf-8")


def load_cache() -> dict:
    try:
        c = json.loads(CACHE_PATH.read_text("utf-8"))
    except Exception:
        c = {}
    c.setdefault("events", {})
    c.setdefault("football_teams", {})
    return c


def save_cache(cache: dict) -> None:
    try:
        CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- HTTP
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SportCal/1.0 (personal use)",
    "Accept": "application/json, text/html, text/calendar, */*",
}


def get_json(url: str, params: dict | None = None, timeout: int = 20,
             headers: dict | None = None):
    r = requests.get(url, params=params, headers={**HEADERS, **(headers or {})}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def get_text(url: str, params: dict | None = None, timeout: int = 20,
             headers: dict | None = None) -> str:
    r = requests.get(url, params=params, headers={**HEADERS, **(headers or {})}, timeout=timeout)
    r.raise_for_status()
    return r.content.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- ICS
def _ics_unescape(s: str) -> str:
    return (s.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\"))


def _ics_dt(value: str, params: dict):
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        return datetime.strptime(value[:8], "%Y%m%d").replace(tzinfo=timezone.utc), True
    if value.endswith("Z"):
        dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt, False
    dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
    tzid = params.get("TZID")
    if tzid:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.replace(tzinfo=ZoneInfo(tzid.strip('"')))
        except Exception:
            pass
    return dt.astimezone().astimezone(timezone.utc), False  # floating -> your local time -> GMT


def parse_ics(text: str, source: str = "") -> list[Event]:
    """Minimal VEVENT parser (no RRULE support - fine for sports calendars)."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)

    raw_events, cur = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            if cur is not None:
                raw_events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            head, _, value = line.partition(":")
            name, *params = head.split(";")
            pd = dict(p.split("=", 1) for p in params if "=" in p)
            cur[name.upper()] = (value, pd)

    events = []
    for r in raw_events:
        try:
            start, all_day = _ics_dt(*r["DTSTART"])
            end = None
            if "DTEND" in r:
                end, _ = _ics_dt(*r["DTEND"])
                if all_day:  # DTEND is exclusive for all-day events
                    end -= timedelta(days=1)
                    if end < start:
                        end = start
            title = _ics_unescape(r.get("SUMMARY", ("(no title)", {}))[0])
            loc = _ics_unescape(r.get("LOCATION", ("", {}))[0])
            uid = r.get("UID", ("", {}))[0]
            link = r.get("URL", ("", {}))[0].strip()
            events.append(Event(
                sport="custom", title=title, start=start, end=end, all_day=all_day,
                subtitle=" · ".join(x for x in (source, loc) if x),
                uid=f"ics:{source}:{uid}:{start.isoformat()}", url=link,
            ))
        except Exception:
            continue
    return events


# ---------------------------------------------------------------- phone version
def export_phone_config(cfg: dict) -> dict:
    """The part of the settings the phone version needs (teams, players, sports, ...)."""
    n = cfg.get("notify", {})
    return {
        "sports": cfg["sports"],
        "football": {"teams": cfg["football"]["teams"], "competitions": cfg["football"]["competitions"]},
        "tennis": cfg["tennis"],
        "fis": cfg["fis"],
        "ics_feeds": cfg["ics_feeds"],
        "ibu_api_key": cfg.get("ibu_api_key", ""),
        "alarm_minutes": n.get("lead", 10) if n.get("enabled", True) else None,
    }


def desktop_dir() -> Path:
    """The real Desktop folder (it may live inside OneDrive); falls back to the app folder."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        if out and Path(out).is_dir():
            return Path(out)
    except Exception:  # noqa: BLE001
        pass
    for cand in (Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"):
        if cand.is_dir():
            return cand
    return APP_DIR
