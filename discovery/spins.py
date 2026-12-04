"""The spin log: every play of the radio channels the feed follows, logged hour by hour.

SomaFM and DI.FM only tell what a channel aired in the last hour or so, and the daily build asks once: it heard
about one hour in twenty-four. Those plays are the best cards the feed has — of the ones rated between 2026-11-15
and 12-04, DI.FM electropop was kept 91% of the time, SomaFM poptron 71%, DI.FM nudisco 62%, against 22% for the day
as a whole — so the other twenty-three hours are worth hearing too.

`python -m discovery spins` (the `spins` job of discover.yml, on every hourly run) asks each channel and adds what it
aired to data/cache/spins.json: station → song → [artist, title, album, the last airtime]. The file is not
committed (it changes every hour and nothing but the next build reads it); actions/cache carries it from run to run.
The build's radio sources (sources/radio.py, sources/difm.py) read the log beside their own live call, so a build
with no log — a first run, an evicted cache — works exactly as it did before. KEXP needs none of this: its API pages
back to the last run's airdate.

The log knows nothing of the profile: which plays are by your artists is decided at build time, with the profile
of the day.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import util
from .util import Http, log, norm, read_versioned, write_versioned

SPINS_VERSION = 1           # {"stations": {"<source name>": {"<artist>|<title>": [artist, title, album, at]}}, "at": <epoch>}
DEFAULT_DAYS = 2            # how long a play stays in the log: every daily build sees all of it at least once
MAX_PER_STATION = 4000      # a guard, far above what a channel airs in DEFAULT_DAYS


def path() -> Path:
    return util.CACHE_DIR / "spins.json"


def days(cfg: dict) -> int:
    return max(1, int(((cfg.get("sources") or {}).get("radio") or {}).get("log_days") or DEFAULT_DAYS))


def read() -> dict[str, dict[str, list]]:
    data = read_versioned(path(), SPINS_VERSION, {})
    stations = data.get("stations") if isinstance(data, dict) else None
    return stations if isinstance(stations, dict) else {}


def add(stations: dict[str, dict[str, list]], station: str, plays: list[dict], now: float | None = None) -> int:
    """Note `plays` ({"artist", "title", "album", "at"}) under `station`; a song aired again keeps its newest
    airtime. Returns how many songs are new to the log."""
    now = now or time.time()
    rows = stations.setdefault(station, {})
    new = 0
    for p in plays:
        artist, title = str(p.get("artist") or "").strip(), str(p.get("title") or "").strip()
        if not artist or not title:
            continue
        key = f"{norm(artist)}|{norm(title)}"
        try:
            at = int(float(p.get("at") or now))
        except (TypeError, ValueError):
            at = int(now)
        old = rows.get(key)
        new += old is None
        if old is None or at >= int(old[3]):
            rows[key] = [artist, title, p.get("album") or None, at]
    return new


def prune(stations: dict[str, dict[str, list]], keep_days: int, now: float | None = None) -> None:
    """Drop plays older than `keep_days`, and the oldest beyond MAX_PER_STATION."""
    floor = (now or time.time()) - keep_days * 86400
    for name in list(stations):
        rows = {k: v for k, v in stations[name].items() if isinstance(v, list) and len(v) == 4 and int(v[3]) >= floor}
        if len(rows) > MAX_PER_STATION:
            rows = dict(sorted(rows.items(), key=lambda kv: -int(kv[1][3]))[:MAX_PER_STATION])
        if rows:
            stations[name] = rows
        else:
            del stations[name]


def merged(station: str, live: list[dict], keep_days: int, now: float | None = None) -> list[dict]:
    """The channel's plays for a build: what it just answered plus what the log heard in the last `keep_days`,
    one row a song, newest airtime first."""
    one = {station: dict(read().get(station) or {})}
    add(one, station, live, now)
    prune(one, keep_days, now)
    rows = sorted((one.get(station) or {}).values(), key=lambda r: -int(r[3]))
    return [{"artist": a, "title": t, "album": album, "at": at} for a, t, album, at in rows]


def collect(cfg: dict, http: Http | None = None) -> dict[str, int]:
    """Ask every followed channel what it aired and add it to the log. Returns station → songs new to the log.
    A channel that fails is skipped (the next hour asks again); nothing here can fail the run."""
    from .sources import difm, radio

    http = http or Http("http_spins", ttl_hours=1)   # only the DI.FM channel list is ever cached, and only for this run
    sources = cfg.get("sources") or {}
    stations = read()
    now = time.time()
    heard: dict[str, int] = {}

    rcfg = sources.get("radio") or {}
    if rcfg.get("enabled", True):
        for channel in rcfg.get("somafm") or []:
            name = f"radio:SomaFM {channel}"
            try:
                heard[name] = add(stations, name, radio.somafm_plays(http, channel), now)
            except Exception as exc:  # noqa: BLE001
                log.warning("spins: %s: %s", name, exc)

    dcfg = sources.get("difm") or {}
    if dcfg.get("enabled", True):
        keys = [str(k).lower() for k in (dcfg.get("channels") or difm.DEFAULT_CHANNELS)]
        try:
            ids = difm.channel_ids(http)
        except Exception as exc:  # noqa: BLE001
            log.warning("spins: the DI.FM channel list failed: %s", exc)
            ids = {}
        for key in keys:
            name = f"radio:DI.FM {key}"
            if key not in ids:
                continue
            try:
                heard[name] = add(stations, name, difm.channel_plays(http, ids[key]), now)
            except Exception as exc:  # noqa: BLE001
                log.warning("spins: %s: %s", name, exc)

    prune(stations, days(cfg), now)
    write_versioned(path(), SPINS_VERSION, {"stations": stations, "at": int(now)})
    log.info("spins: %s · the log holds %d songs over %d channels", " · ".join(f"{n.removeprefix('radio:')} +{c}" for n, c in heard.items()) or "no channel answered",
             sum(len(v) for v in stations.values()), len(stations))
    return heard
