"""Artist watch on YouTube Music: singles/albums of your profile artists (no key; ytmusicapi).

Replaces Spotify's dead Release Radar. The pool is the strongest `pool` artists of the configured `kinds` (the acts
you play, their associates, the Last.fm genre artists); artist browse IDs are cached. Every release from this year and
the backfill window (`backfill.years`) is returned on every run: the feed decides what is fresh and what fills a gap,
and its own first_seen state decides what counts as new.

Who is checked when: the `core` strongest acts and every act you kept a song by lately (`kept_days`, in the pool or
not) are checked on every run, and `top_artists` of the rest a run, rotating through the pool. Until 2026-12-21
everyone took turns, so an act you love was looked at every sixth day, as often as one you never keep: this year's
releases by the 2,000 strongest acts were kept 36% of the time that autumn, those by the next 2,000 10%, and 716 of
the acts you had just kept something by were outside the pool and never looked at. A few requests go out at a time
(`workers`).

New arrivals: the artist page gives a release's year and no date, so a single out this morning looked like one from
January and waited its turn behind it. The cache remembers what each act's page held (`known`): a release that was
not there at the last look has just come out, and carries that day as `arrived`.

Whose page it is: a name is shared, so a page is taken only once it holds a song the station knows the act by, or is
the page of whoever made one (identity.py); `proofs_per_run` of the pages found by name are still checked a run.

The client is the region-pinned one from resolve.ytmusic, so an artist is judged where the playlists are listened
to. data/cache/ytmusic_artists.json (schema CACHE_VERSION): {"ids": {name: browseId | {"miss": date}}, "cursor": n,
"known": {name: {"at": last look, "ids": {release browseId: day it arrived | ""}}}, "proof": {name: the song that
proved the page | "" when none could}};
a miss is retried after util.NEGATIVE_CACHE_DAYS.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from .. import identity
from ..models import Item
from ..profile import ranked_artists
from ..resolve import ytmusic
from ..util import CACHE_DIR, Http, backfill_years, log, miss_expired, miss_row, norm, read_versioned, split_artists, write_versioned

CACHE = CACHE_DIR / "ytmusic_artists.json"
CACHE_VERSION = 2   # 1: ids were browseId | "" (a miss cached for good); 2: misses are {"miss": date}


def _migrate(data: dict, old: int) -> dict | None:
    if old != 1:
        return None
    today = date.today()
    ids = {k: (v if v else miss_row(today)) for k, v in (data.get("ids") or {}).items()}
    return {"ids": ids, "cursor": int(data.get("cursor") or 0)}


def kept_acts(ratings: dict[str, dict], *, days: int, now_ms: float) -> list[str]:
    """The acts you kept a song by in the last `days`, most kept first, but for those you skip far more than you keep."""
    names: dict[str, str] = {}
    tally: dict[str, list[int]] = {}      # act → [keeps lately, keeps, skips]
    for r in ratings.values():
        if r.get("decision") not in ("up", "down"):
            continue
        up = r["decision"] == "up"
        for name in split_artists(r.get("artist"), strict=True):
            n = norm(name)
            if len(n) < 2:
                continue
            names.setdefault(n, name)
            row = tally.setdefault(n, [0, 0, 0])
            row[0] += up and float(r.get("at") or 0) >= now_ms - days * 86_400_000
            row[1 if up else 2] += 1
    good = [(row[0], n) for n, row in tally.items() if row[0] and row[1] * 3 >= row[2]]
    return [names[n] for _, n in sorted(good, key=lambda x: (-x[0], x[1]))]


def plan(cfg: dict, profile: dict, cursor: int) -> tuple[list[dict], list[dict], int]:
    """(the acts to check on every run, this run's share of the rest, how many the rest are)."""
    scfg = cfg["sources"]["ytmusic_artists"]
    ranked = ranked_artists(profile, scfg.get("kinds") or ("direct",), int(scfg.get("pool", 600)))
    first = ranked[: int(scfg.get("core", 0) or 0)]
    have = {norm(e["name"]) for e in first}
    now_ms = (date.today() - date(1970, 1, 1)).days * 86_400_000
    room = int(scfg.get("kept_acts", 0) or 0)       # acts beyond the core, so the ones already in it take none of the places
    for name in kept_acts(profile.get("ratings") or {}, days=int(scfg.get("kept_days", 120) or 0), now_ms=now_ms) if room else ():
        if room <= 0:
            break
        if norm(name) not in have:
            room -= 1
            have.add(norm(name))
            first.append({"name": name})
    rest = [e for e in ranked if norm(e["name"]) not in have]
    if not rest:
        return first, [], 0
    start = cursor % len(rest)
    return first, (rest + rest)[start:start + min(int(scfg.get("top_artists", 150)), len(rest))], len(rest)     # never the same artist twice in a run


def _proof(yt, name: str, page: dict, bid: str, songs: list[str]) -> tuple[str, str]:
    """(whose page this act's is, a song that says so): this one when it lists a song the station knows the act by; else
    the page of whoever made two of them (or the only one there is to ask for): one alone can be a stray remix on a
    namesake's page. This one with "" when nobody did."""
    mine = identity.cores(songs)
    for section in ("songs", "singles", "albums"):
        for r in ((page.get(section) or {}).get("results") or []):
            if hit := identity.cores([r.get("title")]) & mine:
                return bid, min(hit)
    made: dict[str, set[str]] = {}
    for song in songs[:identity.ASK]:
        for r in yt.search(f"{name} {song}", filter="songs", limit=5):
            hit = identity.cores([r.get("title")]) & identity.cores([song])
            act = next((a["id"] for a in r.get("artists") or [] if norm(a.get("name")) == norm(name) and a.get("id")), None)
            if act and hit:
                made.setdefault(act, set()).update(hit)
    if bid in made or not made:
        return bid, min(made.get(bid) or {""})
    best = max(made, key=lambda a: len(made[a]))
    return (best, min(made[best])) if len(made[best]) >= min(2, len(mine)) else (bid, "")


def _look(yt, name: str, row, songs: list[str] | None = None) -> tuple[object, dict | None, str | None]:
    """One act: (its row for the id cache, its artist page or None, the song that proved the page; None when not asked).
    With `songs`, a page that is another act's is replaced by the act's own."""
    bid = row if isinstance(row, str) and row else None
    if bid is None and (row is None or miss_expired(row)):
        try:
            res = yt.search(name, filter="artists", limit=3)
            hit = next((r for r in res if norm(r.get("artist")) == norm(name)), None)
            bid = (hit.get("browseId") or None) if hit else None
        except Exception as exc:  # noqa: BLE001
            log.debug("ytmusic artist search %s: %s", name, exc)
        row = bid or miss_row()
    if not bid:
        return row, None, None
    proof = None
    try:
        page = yt.get_artist(bid)
        if songs:
            right, proof = _proof(yt, name, page, bid, songs)
            if right != bid:
                row, page = right, yt.get_artist(right)
        return row, page, proof
    except Exception as exc:  # noqa: BLE001
        log.debug("ytmusic get_artist %s: %s", name, exc)
        return row, None, None


def _releases(name: str, page: dict, known: dict, since_year: int, today: date, look_days: int) -> list[Item]:
    """The page's releases of the window as items, each new one dated by its arrival; `known` is updated."""
    n = norm(name)
    before = known.get(n)
    # an act read for the first time (or not for a long while) has a page full of releases nobody can date by it
    dated = bool(before) and str(before.get("at") or "") >= (today - timedelta(days=look_days)).isoformat()
    ids: dict[str, str] = dict((before or {}).get("ids") or {})
    recent = (today - timedelta(days=60)).year       # a new arrival is this year's (or, in January, last year's): an old record just uploaded is not new
    out: list[Item] = []
    for section, rtype in (("singles", "Single"), ("albums", "Album")):
        for rel in ((page.get(section) or {}).get("results") or []):
            try:
                year = int(rel.get("year") or 0)
            except ValueError:
                year = 0
            rb = rel.get("browseId")
            if not rb or year < since_year:
                continue
            if year >= today.year - 1 and rb not in ids:
                ids[rb] = today.isoformat() if dated and year >= recent else ""
            thumbs = rel.get("thumbnails") or []
            out.append(Item(
                artist=name, title=rel.get("title") or "", kind="release", release=rel.get("title"),
                release_type=rtype, sources=["ytmusic"], tags=[], stated_year=year or None,
                links={"youtube music": f"https://music.youtube.com/browse/{rb}"},
                artwork=thumbs[-1]["url"] if thumbs else None, arrived=date.fromisoformat(ids[rb]) if ids.get(rb) else None,
            ))
    known[n] = {"at": today.isoformat(), "ids": ids}
    return out


def fetch(cfg: dict, profile: dict, http: Http) -> list[Item]:
    scfg = cfg["sources"]["ytmusic_artists"]
    cache = read_versioned(CACHE, CACHE_VERSION, {"ids": {}, "cursor": 0}, migrate=_migrate)
    ids: dict = cache.setdefault("ids", {})
    known: dict = cache.setdefault("known", {})
    cache.pop("seen", None)   # older builds hid a release after its first sighting; the feed keeps items for the freshness window
    start = int(cache.get("cursor", 0) or 0)
    first, turn, rest = plan(cfg, profile, start)
    # the acts checked longest ago lead, so a run cut short by the clock starts the next one where it stopped
    first.sort(key=lambda e: str((known.get(norm(e["name"])) or {}).get("at") or ""))
    batch = first + turn
    if not batch:
        return []
    yt = ytmusic(cfg)
    workers = max(1, int(scfg.get("workers", 1) or 1))
    today = date.today()
    # this year's releases, and the backfill window's when the feed may look further back
    since_year = today.year - backfill_years(cfg)
    look_days = int(scfg.get("arrival_days", 21) or 0)
    out: list[Item] = []
    songs = identity.KnownSongs.load(profile)
    proof: dict[str, str] = cache.setdefault("proof", {})
    proofs, asked, moved = int(scfg.get("proofs_per_run", 800) or 0), 0, 0
    done = 0
    deadline = getattr(http, "deadline", None) if http is not None else None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while done < len(batch):
            if deadline is not None and deadline.expired:
                log.warning("ytmusic artists: time budget spent after %d of %d artists; the rest are next run's", done, len(batch))
                break
            part = batch[done:done + workers * 5]
            ask = {}
            for e in part:
                n = norm(e["name"])
                if n not in proof and len(ask) + asked < proofs:
                    ask[n] = songs.of(e["name"])
            asked += len(ask)
            for e, (row, page, by) in zip(part, pool.map(lambda e: _look(yt, e["name"], ids.get(norm(e["name"])), ask.get(norm(e["name"]))), part), strict=True):  # noqa: B023
                n = norm(e["name"])
                if by is not None or (n in ask and not ask[n] and page):
                    proof[n] = by or ""
                if ids.get(n) and ids[n] != row:        # another page: what the old one held says nothing about this one
                    known.pop(n, None)
                    moved += 1
                ids[n] = row
                if page:
                    out.extend(_releases(e["name"], page, known, since_year, today, look_days))
            done += len(part)
    if rest:
        cache["cursor"] = (start + max(0, done - len(first))) % rest    # only what was actually checked; the rest comes round next run
    write_versioned(CACHE, CACHE_VERSION, cache)
    fresh = sum(1 for i in out if i.arrived == today)
    if asked:
        log.info("ytmusic artists: %d pages checked against the songs the station knows the act by; %d were another act's", asked, moved)
    log.info("ytmusic artists: %d of %d checked (%d on every run, %d of the other %d; cursor %d), %d releases, %d new since the last look",
             done, len(batch), min(done, len(first)), max(0, done - len(first)), rest, cache.get("cursor", 0), len(out), fresh)
    return out
