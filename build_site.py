"""Build the phone site's data: site/events.json and site/calendar.ics.

Run by the GitHub Action every ~30 minutes (or by hand: `python build_site.py`).
It reuses the desktop app's own fetching code (core.py / providers.py), driven by phone_config.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("SPORTCAL_HOME", tempfile.mkdtemp(prefix="sportcal_"))  # core.py wants a folder

import requests  # noqa: E402

import core  # noqa: E402
import providers  # noqa: E402
from core import SPORTS, Event  # noqa: E402

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "site"
DAYS_BACK, DAYS_AHEAD = 30, 100
# how long an event is assumed to last in the .ics file (the data sources only give start times)
DURATION = {"football": 2.0, "f1": 2.0, "fis": 1.5, "biathlon": 1.5, "tennis": 3.0}


STATIC_FILES = ["index.html", "manifest.webmanifest", "sw.js", "icon-192.png", "icon-512.png",
                "apple-touch-icon.png"]


def load_config(path: Path | None = None) -> dict:
    path = path or ROOT / "phone_config.json"
    user = json.loads(path.read_text("utf-8")) if path.exists() else {}
    return core._merge(core.DEFAULT_CONFIG, user)


def find_profiles() -> list[tuple[str, Path]]:
    """('', phone_config.json) is you; every profiles/<name>.json becomes its own page at /<name>/."""
    out = [("", ROOT / "phone_config.json")]
    folder = ROOT / "profiles"
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        name = f.stem.lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", name) or (OUT / name).is_file():
            print(f"skipping profiles/{f.name}: use only letters, numbers and dashes in the name",
                  file=sys.stderr)
            continue
        out.append((name, f))
    return out


def previous_events(name: str = "") -> list[dict]:
    """Last published events.json, so a source that fails today can keep showing its old data."""
    base = os.environ.get("PREVIOUS_URL", "").rstrip("/")
    if not base:
        return []
    try:
        r = requests.get(f"{base}/{name + '/' if name else ''}events.json", timeout=20)
        r.raise_for_status()
        return r.json().get("events", [])
    except Exception:  # noqa: BLE001  (first run, or Pages not live yet)
        return []


# ---- football teams can be given as plain names ("Arsenal"); look up their ESPN ids here
_catalogue: dict = {}


def _best_match(query: str, teams: dict) -> tuple[str, str] | None:
    q = core.norm(query)
    if not q:
        return None
    named = [(i, n, core.norm(n)) for i, n in teams.items()]
    for test in (lambda n: n == q, lambda n: n.startswith(q), lambda n: q in n):
        hits = sorted((x for x in named if test(x[2])), key=lambda x: len(x[2]))
        if hits:
            return hits[0][0], hits[0][1]
    return None


def resolve_teams(entries: list, warn) -> list[dict]:
    out = []
    for item in entries:
        if isinstance(item, dict) and item.get("id"):
            out.append({"id": str(item["id"]), "name": item.get("name") or str(item["id"])})
            continue
        asked = item if isinstance(item, str) else str((item or {}).get("name", ""))
        if "all" not in _catalogue:
            try:
                _catalogue["all"] = providers.list_football_teams(list(providers.FOOTBALL_COMPETITIONS))
            except Exception:  # noqa: BLE001
                _catalogue["all"] = {}
        found = _best_match(asked, _catalogue["all"])
        if not found:
            try:
                found = _best_match(asked, providers.search_football_teams(asked))
            except Exception:  # noqa: BLE001
                found = None
        if found:
            out.append({"id": found[0], "name": found[1]})
        else:
            warn(f"couldn't find a football team called \u201c{asked}\u201d")
    return out


# ---- which settings each source depends on (so identical work isn't repeated for every profile)
def _deps(sport: str, cfg: dict):
    return {"football": cfg["football"]["teams"], "tennis": cfg["tennis"], "fis": cfg["fis"],
            "custom": cfg["ics_feeds"], "biathlon": cfg.get("ibu_api_key", "")}.get(sport, "")


def run_sources(cfg: dict, memo: dict, old: list[dict]) -> tuple[list[dict], dict]:
    today = date.today()
    start, end = today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_AHEAD)
    enabled = [(s, fn) for s, fn in providers.PROVIDERS.items() if cfg["sports"].get(s, True)]

    def one(item):
        sport, fn = item
        key = (sport, json.dumps(_deps(sport, cfg), sort_keys=True, default=str))
        if key in memo:
            return (sport,) + memo[key]
        warnings: list[str] = []
        try:
            res = ([e.to_dict() for e in fn(cfg, start, end, warnings.append)], warnings, None)
        except Exception as e:  # noqa: BLE001
            res = (None, warnings, str(e))
        memo[key] = res
        return (sport,) + res

    events, status = [], {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        for sport, evs, warnings, err in ex.map(one, enabled):
            if err is None:
                events += evs
                status[sport] = {"ok": True, "count": len(evs), "warnings": warnings[:5]}
            else:
                kept = [e for e in old if e.get("sport") == sport]
                events += kept
                status[sport] = {"ok": False, "stale": bool(kept), "count": len(kept),
                                 "error": err[:300], "warnings": warnings[:5]}
    return events, status


# ---------------------------------------------------------------- calendar.ics
def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> list[str]:
    """RFC 5545: lines are at most 75 octets; continuation lines start with a space."""
    out, data, limit = [], line.encode("utf-8"), 75
    while len(data) > limit:
        cut = limit
        while (data[cut] & 0xC0) == 0x80:  # don't split a multi-byte character
            cut -= 1
        out.append(data[:cut].decode("utf-8"))
        data, limit = data[cut:], 74
    out.append(data.decode("utf-8"))
    return [out[0]] + [" " + x for x in out[1:]]


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def build_ics(events: list[Event], alarm_minutes) -> str:
    stamp = _utc(datetime.now(timezone.utc))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Sport Calendar//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "X-WR-CALNAME:Sport Calendar", "X-PUBLISHED-TTL:PT1H",
             "REFRESH-INTERVAL;VALUE=DURATION:PT1H"]
    for e in events:
        uid = hashlib.sha1(f"{e.uid}|{e.start.isoformat()}".encode()).hexdigest() + "@sportcal"
        label = SPORTS.get(e.sport, (e.sport,))[0]
        lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"SUMMARY:{_esc(f'{label}: {e.title}')}"]
        if e.all_day:
            first = e.start.astimezone(timezone.utc).date()
            last = (e.end or e.start).astimezone(timezone.utc).date()
            lines += [f"DTSTART;VALUE=DATE:{first:%Y%m%d}",
                      f"DTEND;VALUE=DATE:{max(last, first) + timedelta(days=1):%Y%m%d}"]
        else:
            hours = DURATION.get(e.sport, 1.0)
            end = e.end if e.end and e.end > e.start else e.start + timedelta(hours=hours)
            lines += [f"DTSTART:{_utc(e.start)}", f"DTEND:{_utc(end)}"]
        if e.subtitle:
            lines.append(f"LOCATION:{_esc(e.subtitle)}")
        desc = "\n".join(x for x in (e.subtitle, e.detail, e.url) if x)
        if e.time_text:
            desc += f"\n(start time {e.time_text}, venue time - approximate)"
        if desc:
            lines.append(f"DESCRIPTION:{_esc(desc)}")
        if e.url:
            lines.append(f"URL:{e.url}")
        if alarm_minutes is not None and not e.all_day:
            trig = "PT0S" if alarm_minutes <= 0 else f"-PT{int(alarm_minutes)}M"
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(e.title)}",
                      f"TRIGGER:{trig}", "END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(x for raw in lines for x in _fold(raw)) + "\r\n"


# ---------------------------------------------------------------- main
def build_profile(name: str, cfg_path: Path, memo: dict) -> tuple[int, bool]:
    """Build one person's page. Returns (event count, whether anything usable came back)."""
    cfg = load_config(cfg_path)
    notes: list[str] = []
    cfg["football"]["teams"] = resolve_teams(cfg["football"]["teams"], notes.append)
    raw, status = run_sources(cfg, memo, previous_events(name))
    if notes and "football" in status:
        status["football"]["warnings"] = (notes + status["football"]["warnings"])[:5]
    events = []
    for d in raw:
        try:
            events.append(Event.from_dict(d))
        except Exception:  # noqa: BLE001
            continue
    events.sort(key=lambda e: e.start)

    out = OUT / name if name else OUT
    out.mkdir(parents=True, exist_ok=True)
    if name:  # a person's page is a full copy of the site in its own folder
        for f in STATIC_FILES:
            if (OUT / f).exists():
                shutil.copy(OUT / f, out / f)
    meta = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "title": cfg.get("title") or "Sport Calendar",
            "following": {"teams": [t["name"] for t in cfg["football"]["teams"]],
                          "players": cfg["tennis"]["players"]},
            "sports": {k: {"label": v[0], "color": v[1]} for k, v in SPORTS.items()},
            "status": status}
    (out / "events.json").write_text(
        json.dumps({"meta": meta, "events": [e.to_dict() for e in events]},
                   ensure_ascii=False, separators=(",", ":")), "utf-8")
    (out / "calendar.ics").write_text(build_ics(events, cfg.get("alarm_minutes", 10)), "utf-8", newline="")

    print(f"--- {name or '(main page)'}: {len(events)} events")
    for sport, st in status.items():
        flag = "ok " if st["ok"] else "FAILED"
        print(f"  {flag:7}{sport:10}{st['count']:5} events  {st.get('error', '')[:100]}")
    for n in notes:
        print("  note:", n)
    usable = not status or any(s["ok"] or s.get("stale") for s in status.values())
    return len(events), usable


def main() -> int:
    memo: dict = {}
    results = [build_profile(name, path, memo) for name, path in find_profiles()]
    print(f"wrote {len(results)} page(s)")
    if not any(ok for _, ok in results):
        print("Every source failed - not publishing an empty calendar.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
