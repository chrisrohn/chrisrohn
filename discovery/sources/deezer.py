"""Deezer public catalog API (free, no key for catalog endpoints).

  * newest albums of your top-N profile artists  → GET /search/artist, GET /artist/{id}/albums
    (the acts you play, their associates and the genre artists — `kinds`; back to the backfill window)
  * the last weeks' releases of the strongest similar and genre acts (`new_kinds`, `new_artists`, `new_days`)
  * optional: related artists' newest albums      → GET /artist/{id}/related   (Spotify's dead "related artists")
  * editorial new releases by genre               → GET /editorial/{genre_id}/releases
    (compilations and sped-up / slowed / nightcore / karaoke / tribute / 8-bit knock-offs are skipped)

An act is found by its songs, not by its name alone (identity.py): of the pages with its name, the one whose tracks the
station plays the most of. Ids are cached in data/cache/deezer_artists.json (schema ID_CACHE_VERSION): name → {"id",
"shared": how many songs it shares with the station, 0 when the name alone had to do}, or {"miss": date} for an act Deezer does not have, retried after
util.NEGATIVE_CACHE_DAYS. The artists are asked `workers` at a time, inside
Deezer's limit of 50 requests in 5 seconds; over it Deezer answers 200 with an error in the body, which is waited out
(`_get`) and never taken for "no such artist" or "no albums". Look-back: `sources.deezer.days`, else
listenbrainz_fresh.days, else 10 — for the editorial feeds; the artists' albums reach back to `backfill.years`
(util.backfill_since) when that is further.
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

from .. import identity
from ..models import Item
from ..profile import ranked_artists
from ..util import CACHE_DIR, Http, backfill_since, log, miss_expired, miss_row, norm, parse_date, read_versioned, source_days, write_versioned

API = "https://api.deezer.com"
ID_CACHE = CACHE_DIR / "deezer_artists.json"
ID_CACHE_VERSION = 3   # 1: name → id | null (a miss cached for good); 2: misses are {"miss": date}; 3: {"id", "shared"}, an id without "shared" was found by name alone and is checked
PAGES = 4              # of the pages with an act's name, how many (the most followed first) have their tracks compared
QUOTA_WAIT = 5.0       # seconds: the window Deezer counts requests in
BUSY = (4, 700)        # its error codes for "over the quota" and "service busy"; any other is final (an id that is gone)
KNOCKOFF = re.compile(r"sped.?up|slowed|nightcore|karaoke|tribute|8.?bit", re.I)


def _migrate_ids(data: dict, old: int) -> dict | None:
    """v1, v2 → v3: keep every id as unproved (found by name), so it is checked against the act's songs on its next turn;
    a null (v1: a miss cached for good) becomes a dated miss, retried in a month."""
    if old not in (1, 2):
        return None
    today = date.today()
    return {k: ({"id": v} if isinstance(v, int) else v if v else miss_row(today)) for k, v in data.items()}


def _get(http: Http, url: str, params: dict) -> dict[str, Any]:
    """A Deezer answer. An error comes as HTTP 200 with {"error": {"code": ...}}: over the quota it is asked again after
    the window, past the response cache (which has just kept the error); one that stays, or any other, is raised."""
    data = http.get(url, params=params)
    for _ in range(2):
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict) or error.get("code") not in BUSY:
            break
        time.sleep(QUOTA_WAIT)
        data = http.get(url, params=params, cache=False)
    if not isinstance(data, dict) or data.get("error"):
        raise RuntimeError(f"deezer: {data.get('error') if isinstance(data, dict) else 'unexpected answer'}")
    return data


def _by_songs(http: Http, name: str, songs: list[str]) -> tuple[int | None, int]:
    """(the act's page among those of its name, how many of `songs` its most played tracks hold). The page that shares
    the most songs with the station is the act's: one song is not enough, a stray remix sits on many a namesake's page.
    With no song shared, the page most people follow."""
    n, mine = norm(name), identity.cores(songs)
    pages = {a["id"]: int(a.get("nb_fan") or 0) for a in _get(http, f"{API}/search/artist", {"q": name, "limit": 25}).get("data") or [] if norm(a.get("name")) == n and a.get("id")}
    if mine:            # the search of names misses some: the makers of its most played songs are candidates too
        for song in songs[:identity.ASK if not pages else 1]:
            for tr in _get(http, f"{API}/search", {"q": f"{name} {song}", "limit": 10}).get("data") or []:
                act = tr.get("artist") or {}
                if norm(act.get("name")) == n and act.get("id") and identity.cores([tr.get("title")]) & mine:
                    pages.setdefault(act["id"], 0)
    best = (0, -1, None)
    for aid, fans in sorted(pages.items(), key=lambda p: -p[1])[:PAGES]:
        shared = len(mine & identity.cores(t.get("title") for t in _get(http, f"{API}/artist/{aid}/top", {"limit": 100}).get("data") or [])) if mine else 0
        best = max(best, (shared, fans, aid), key=lambda b: b[:2])
    return best[2], best[0]


def _artist_id(http: Http, name: str, cache: dict, songs: list[str] | None = None) -> int | None:
    n = norm(name)
    row = cache.get(n) or {}
    if row.get("id") and "shared" in row:
        return row["id"]
    if row and not row.get("id") and not miss_expired(row):
        return None
    try:
        aid, shared = _by_songs(http, name, songs or [])
        aid = aid or row.get("id")           # nobody listed under the name today: the page known so far stays
    except Exception as exc:  # noqa: BLE001
        log.debug("deezer search %s: %s", name, exc)
        return row.get("id")
    cache[n] = {"id": aid, "shared": shared} if aid else miss_row()
    return aid


def _albums(http: Http, aid: int, artist_name: str, since: date, tags: list[str], via: str) -> list[Item]:
    out: list[Item] = []
    try:
        data = _get(http, f"{API}/artist/{aid}/albums", {"limit": 15})
    except Exception as exc:  # noqa: BLE001
        log.debug("deezer albums %s: %s", aid, exc)
        return out
    for al in data.get("data") or []:
        rd = parse_date(al.get("release_date"))
        if not rd or rd < since:
            continue
        rt = (al.get("record_type") or "").lower()
        if rt == "compile" or KNOCKOFF.search(al.get("title") or ""):
            continue
        out.append(Item(
            artist=artist_name,
            title=al.get("title") or "",
            kind="release",
            release=al.get("title"),
            release_type={"single": "Single", "ep": "EP", "album": "Album"}.get(rt, rt.title() or None),
            release_date=rd,
            tags=tags,
            sources=[via],
            links={"deezer": al.get("link") or f"https://www.deezer.com/album/{al.get('id')}"},
            artwork=al.get("cover_medium") or al.get("cover"),
        ))
    return out


def fetch(cfg: dict, profile: dict, http: Http) -> list[Item]:
    scfg = cfg["sources"]["deezer"]
    days = source_days(cfg, "deezer")
    since = date.today() - timedelta(days=days)
    artists_since = min(since, backfill_since(cfg) or since)   # the artists' albums may reach back into the backfill window
    cache = read_versioned(ID_CACHE, ID_CACHE_VERSION, {}, migrate=_migrate_ids)
    known = identity.KnownSongs.load(profile)
    out: list[Item] = []

    ranked = ranked_artists(profile, scfg.get("kinds") or ("direct",), int(scfg.get("top_artists", 150)))
    # the strongest similar and genre acts after them, for what they released in the last few weeks only
    new_since = date.today() - timedelta(days=int(scfg.get("new_days", 21) or 0))
    own = {norm(e["name"]) for e in ranked}
    near = [e for e in ranked_artists(profile, scfg.get("new_kinds") or (), int(scfg.get("new_artists", 0) or 0)) if norm(e["name"]) not in own] if scfg.get("new_artists") and scfg.get("new_kinds") else []
    since_of = {norm(e["name"]): new_since for e in near}
    ranked = ranked + near
    related_n = int(scfg.get("related_per_artist", 0))
    seen_ids: set[int] = set()
    watched: list[tuple[int, str]] = []
    workers = max(1, int(scfg.get("workers", 1) or 1))
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while done < len(ranked):
            if getattr(http, "deadline", None) and http.deadline.expired:
                log.warning("deezer: time budget spent after %d of %d artists; the editorial feeds still run", done, len(ranked))
                break
            part = ranked[done:done + workers * 5]
            done += len(part)
            todo: list[tuple[int, str]] = []
            for e, aid in zip(part, pool.map(lambda e: _artist_id(http, e["name"], cache, known.of(e["name"])), part), strict=True):
                if aid and aid not in seen_ids:
                    seen_ids.add(aid)
                    todo.append((aid, e["name"]))
            for got in pool.map(lambda t: _albums(http, t[0], t[1], since_of.get(norm(t[1]), artists_since), [], "deezer"), todo):
                out.extend(got)
            watched.extend(todo)
    log.info("deezer: %d of %d artists checked (%d on Deezer), %d releases", done, len(ranked), len(watched), len(out))
    if related_n:
        for aid, _name in watched:
            try:
                rel = _get(http, f"{API}/artist/{aid}/related", {"limit": related_n})
            except Exception:  # noqa: BLE001
                rel = {}
            for ra in rel.get("data") or []:
                rid = ra.get("id")
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                cache.setdefault(norm(ra.get("name")), {"id": rid})
                out.extend(_albums(http, rid, ra.get("name") or "", artists_since, [], "deezer-related"))

    for gid in scfg.get("editorial_genres") or []:
        try:
            data = _get(http, f"{API}/editorial/{gid}/releases", {"limit": 100})
        except Exception as exc:  # noqa: BLE001
            log.warning("deezer editorial %s: %s", gid, exc)
            continue
        for al in data.get("data") or []:
            rd = parse_date(al.get("release_date"))
            if not rd or rd < since:
                continue
            artist = (al.get("artist") or {}).get("name") or ""
            if not artist:
                continue
            rt = (al.get("record_type") or "").lower()
            if rt == "compile" or KNOCKOFF.search(al.get("title") or ""):
                continue
            out.append(Item(
                artist=artist,
                title=al.get("title") or "",
                kind="release",
                release=al.get("title"),
                release_type={"single": "Single", "ep": "EP", "album": "Album"}.get(rt),
                release_date=rd,
                tags=[],
                sources=["deezer-editorial"],
                links={"deezer": al.get("link") or f"https://www.deezer.com/album/{al.get('id')}"},
                artwork=al.get("cover_medium") or al.get("cover"),
            ))
    write_versioned(ID_CACHE, ID_CACHE_VERSION, cache)
    return out
