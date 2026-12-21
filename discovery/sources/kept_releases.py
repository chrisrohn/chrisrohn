"""More from a release you kept: the rest of the album or EP behind every song you gave a thumbs-up.

A release becomes one card, its title track or its opener (resolve._album_track), so a ten-song album by an act you
love had one chance to be heard and nine songs nobody was ever shown. Measured on 2026-12-21: once you have kept a
song, the next one from the same release is kept 64% of the time (24% when the first was skipped, 25% for a card in
general), and the releases kept over 120 days held about 4,300 tracks that had been offered as 971 cards.

So each release of the backfill window with a song you kept in the last `kept_days` is opened on YouTube Music, the
newest keep first and `lookups_per_run` a run (ytmusicapi, no API quota), and its track list is remembered in
data/cache/kept_releases.json. The songs you have not rated or filed become candidates, the most played first and
`per_release` at a time. They carry their audio track already, so they cost the resolver nothing; the rotation, the
keep model and the day's bar treat them like any other card. A release is left alone once you have skipped
`stop_after_skips` more of its songs than you kept.

Not offered: another version of a song already rated (the radio edit, the instrumental; a remix by a named act is its
own track), a live or demo take, a song outside the feed's length range, a compilation's songs by other acts.
"""
from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

from .. import resolve
from ..models import Item
from ..util import CACHE_DIR, Http, backfill_years, log, norm, read_versioned, write_versioned

CACHE = CACHE_DIR / "kept_releases.json"
CACHE_VERSION = 1
SOURCE = "ytmusic:kept"
DAY_MS = 86_400_000
RETRY_DAYS = 14          # a release that would not open is asked again after this
_COUNT = re.compile(r"([\d.,]+)\s*([KMB]?)", re.I)


def plays(text: Any) -> int:
    """YouTube Music's own count on an album row ("1.2M plays") as a number; 0 when it states none."""
    m = _COUNT.search(str(text or ""))
    if not m:
        return 0
    try:
        n = float(m.group(1).replace(",", ""))
    except ValueError:
        return 0
    return int(n * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()])


def seeds(ratings: dict[str, dict], rows: dict[str, Any], *, since_year: int, kept_after_ms: float) -> list[dict]:
    """The releases to open, the newest keep first: {"id", "artist", "at", "up", "down"}. `rows` is the resolver's
    cache, which knows the release each rated song sits on; a release known to hold a single track is left out."""
    out: dict[str, dict] = {}
    for key, r in ratings.items():
        if r.get("decision") not in ("up", "down"):
            continue
        yt = (rows.get(key) or {}).get("yt") or {}
        rid = yt.get("albumBrowseId")
        if not rid or yt.get("trackCount") == 1:
            continue
        s = out.setdefault(rid, {"id": rid, "artist": r.get("artist") or "", "at": 0, "up": 0, "down": 0, "year": 0})
        if r["decision"] == "down":
            s["down"] += 1
            continue
        s["up"] += 1
        at = int(r.get("at") or 0)
        if at >= s["at"]:
            s["at"], s["artist"] = at, r.get("artist") or s["artist"]
        with contextlib.suppress(TypeError, ValueError):
            s["year"] = max(s["year"], int(yt.get("year") or r.get("year") or 0))
    kept = [s for s in out.values() if s["up"] and s["at"] >= kept_after_ms and s["year"] >= since_year]
    return sorted(kept, key=lambda s: (-s["at"], s["id"]))


def _open(yt, rid: str) -> dict | None:
    """One release's track list in the shape the cache keeps. An id that is a playlist's (rows from before
    2026-12-21 remember those) is turned into the release's first. None when it would not open."""
    try:
        bid = rid if rid.startswith("MPRE") else yt.get_album_browse_id(rid)
        if not bid:
            return None
        d = yt.get_album(bid)
    except Exception as exc:  # noqa: BLE001
        log.debug("kept release %s: %s", rid, exc)
        return None
    thumbs = d.get("thumbnails") or []
    tracks = []
    for t in d.get("tracks") or []:
        if not t.get("videoId") or not t.get("title") or t.get("isAvailable") is False:
            continue
        tracks.append({"v": t["videoId"], "t": t["title"], "a": [x.get("name") for x in (t.get("artists") or []) if x.get("name")],
                       "d": t.get("duration"), "k": t.get("videoType"), "n": plays(t.get("views"))})
    return {"bid": bid, "title": d.get("title"), "type": d.get("type"), "year": d.get("year"), "pl": d.get("audioPlaylistId"),
            "art": thumbs[-1].get("url") if thumbs else None, "tracks": tracks}


def candidates(rel: dict, seed: dict, rated: Iterable[str], filed: set[str], songs: set[str], bounds) -> list[Item]:
    """The release's songs still to be heard, the most played first. `rated` and `filed` are the card ids and the
    uploads already judged or in a playlist; `songs` the core titles of this act's songs already judged, so another
    version of one of them is not offered as something new."""
    rated = set(rated)
    try:
        year = int(rel.get("year") or 0) or None
    except (TypeError, ValueError):
        year = None
    total = len(rel.get("tracks") or [])
    taken = set(songs)
    out: list[Item] = []
    order = sorted(enumerate(rel.get("tracks") or []), key=lambda e: (-int(e[1].get("n") or 0), e[0]))
    for _, t in order:
        if t["v"] in filed or t.get("k") != resolve.ATV or not resolve.length_ok(t.get("d"), bounds):
            continue
        if t.get("a") and not resolve.artist_agrees(seed["artist"], t["a"]):
            continue
        if resolve.version_mismatch(resolve._core(t["t"]), t["t"], rel.get("title")) and not resolve.named_remixer(t["t"]):
            continue
        it = Item(
            artist=seed["artist"], title=t["t"], kind="track", release=rel.get("title"), release_type=rel.get("type"), stated_year=year,
            sources=[SOURCE], links={"youtube music": f"https://music.youtube.com/browse/{rel['bid']}"}, artwork=rel.get("art"), from_kept=rel.get("title"),
            youtube={"videoId": t["v"], "title": t["t"], "artists": t.get("a") or [seed["artist"]], "album": rel.get("title"), "albumBrowseId": rel["bid"],
                     "duration": t.get("d"), "thumbnail": rel.get("art"), "year": rel.get("year"), "videoType": t["k"], "via": "kept-release",
                     "trackCount": total, "playlistId": rel.get("pl")},
        ).normalize_credit()
        core = resolve._core(it.title)
        if it.key in rated or (core in taken and not it.remixer):
            continue
        if not it.remixer:
            taken.add(core)
        out.append(it)
    return out


def fetch(cfg: dict, profile: dict, http: Http) -> list[Item]:
    scfg = cfg["sources"]["kept_releases"]
    ratings: dict[str, dict] = profile.get("ratings") or {}
    if not ratings:
        return []
    today = date.today()
    now_ms = (today - date(1970, 1, 1)).days * DAY_MS
    since_year = today.year - backfill_years(cfg)
    rows = resolve._load_cache(today.isoformat())
    wanted = seeds(ratings, rows, since_year=since_year, kept_after_ms=now_ms - int(scfg.get("kept_days", 120)) * DAY_MS)
    cache = read_versioned(CACHE, CACHE_VERSION, {"releases": {}})
    known: dict[str, dict] = cache.setdefault("releases", {})
    retry = (today - timedelta(days=RETRY_DAYS)).isoformat()
    due = [s["id"] for s in wanted if s["id"] not in known or ("miss" in known[s["id"]] and known[s["id"]]["miss"] < retry)]
    due = due[: int(scfg.get("lookups_per_run", 400))]
    opened = 0
    if due:
        yt = resolve.ytmusic(cfg)
        workers = max(1, int(scfg.get("workers", 4)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(due), workers * 5):
                deadline = getattr(http, "deadline", None)
                if deadline is not None and deadline.expired:
                    break
                part = due[i:i + workers * 5]
                for rid, rel in zip(part, pool.map(lambda r: _open(yt, r), part), strict=True):
                    known[rid] = rel or {"miss": today.isoformat()}
                    opened += 1

    saved = profile.get("saved") or {}
    rated = set(ratings) | set(saved)
    filed = {str(v.get("videoId")) for v in [*saved.values(), *ratings.values()] if isinstance(v, dict) and v.get("videoId")}
    songs: dict[str, set[str]] = {}
    for v in [*saved.values(), *ratings.values()]:
        if isinstance(v, dict) and v.get("artist") and v.get("title"):
            songs.setdefault(norm(v["artist"]), set()).add(resolve._core(v["title"]))
    bounds = resolve.length_bounds(cfg)
    per, stop = int(scfg.get("per_release", 3)), int(scfg.get("stop_after_skips", 2))
    out: list[Item] = []
    seen: set[str] = set()
    releases = 0
    for s in wanted:
        rel = known.get(s["id"]) or {}
        # two ids can name one release (its playlist's from an old row, its own from a new one): once is enough
        if not rel.get("tracks") or rel["bid"] in seen or s["down"] >= s["up"] + stop:
            continue
        seen.add(rel["bid"])
        got = candidates(rel, s, rated, filed, songs.get(norm(s["artist"]), set()), bounds)[:per]
        releases += bool(got)
        out.extend(got)
    # a release nobody has kept a song of lately is forgotten, so the file stays the size of the window
    live = {s["id"] for s in wanted}
    write_versioned(CACHE, CACHE_VERSION, {"releases": {k: v for k, v in known.items() if k in live}})
    log.info("kept releases: %d releases with a song you kept, %d opened this run, %d still to open; %d songs from %d of them", len(wanted), opened,
             sum(1 for s in wanted if s["id"] not in known), len(out), releases)
    return out
