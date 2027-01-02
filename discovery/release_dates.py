"""Official release dates: the day a song first came out, from everyone who states one, and never a sighting.

A blog post, a radio play and a playlist entry say when somebody *noticed* a song. Until 2027-01-02 that day stood in
for the release date of any card nobody had dated (105 of 313 that day), and the year lookups threw the month and the
day away. Now every date is evidence with a source, kept as it was stated ("2026-12-18", "2026-12", "2026": a partial
date stays partial), and this module settles the one the feed is ordered, shared out and filed by.

Who is asked, and what each date is worth:
  * MusicBrainz: the earliest *official* release holding this very recording (years.py; promos, bootlegs, compilations
    and DJ mixes do not count). The reference for anything a few weeks old; its volunteers lag on this week's music.
  * Deezer: the earliest album, EP or single holding the track. Same-day for new music, and it gives the ISRC.
  * Apple Music: the track's own release date (the full chain in years.py asks it).
  * YouTube Music: "Released on: YYYY-MM-DD" in the audio track's description, which is the *original release date* of
    the label's own delivery. The upload's publish date is only a weak hint and never makes a song new by itself.
  * the sources that found the song (ListenBrainz, Bandcamp, KEXP, Apple's charts…), when they state a release date.

How they are settled (`settle`):
  * The song's *first* release counts: a single out in October is October's, whatever day its album follows.
  * The date lies in the verified year (years.decide) and the year playlist is that year: one answer, never two.
  * A remix, a live take or another version is a recording of its own: every source is asked for that take and matched on
    it (editions.same_recording), so a 2026 remix of a 1983 song is dated 2026. One dated years before its own ISRC is
    doubted, because that is what the original's year on a modern remix looks like.
  * Stores disagree by days over the same release; within AGREE_DAYS the day most catalogues name wins.
  * Two things prove a date wrong whoever states it. The station's own scrobble log: a song played in 2014 did not come
    out in 2026 (`first_played`). And the ISRC, which is assigned before a recording is released: one from years
    earlier means old music delivered again. Such a song is never "new".

What counts as new is strict: a date not out yet, doubted, resting on a weak hint or not looked up keeps a song out of
the recent shares until it is settled (`is_settled`); a bare year is never recent, and a month counts from its first day.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import util
from .models import Item
from .util import Deadline, earliest_iso, iso_start, log, read_versioned, write_versioned

SCAN_FILE = "release_dates.json"      # data/cache: {"rows": {key: {"at", "seen", "dates": {source: iso}, "isrc", "video"}}}
SCAN_VERSION = 1
AGREE_DAYS = 14         # dates this close describe one release (a store's own day, a time zone, a region)
PLAYED_GRACE = 45       # a promo or an early play this many days ahead of the release does not contradict its date
ISRC_LAG = 4            # an ISRC this many years older than the date: the recording existed long before (up to 3 is ordinary)
ARCHIVE_YEARS = 5       # "(1977 Alternate Version)" released in 2026: a first release, and not new music
RETRY_DAYS = 3          # a song nobody had a day for is asked again after this
# whose word a date is: two sources of one family agreeing is one catalogue asked twice
FAMILY = {"musicbrainz": "musicbrainz", "musicbrainz-search": "musicbrainz", "musicbrainz-isrc": "musicbrainz", "listenbrainz": "musicbrainz",
          "deezer": "deezer", "itunes": "apple", "apple": "apple", "youtube-released": "youtube", "ytmusic-date": "youtube"}
ORDER = ("musicbrainz", "youtube", "apple", "deezer")      # on a tie, whose day is taken
WEAK = {"ytmusic-date"}
NAME = {"musicbrainz": "MusicBrainz", "youtube": "YouTube Music", "apple": "Apple Music", "deezer": "Deezer", "bandcamp": "Bandcamp", "radio": "KEXP", "spotify": "Spotify"}
_RECORDED = re.compile(r"[\(\[][^\)\]]*\b((?:19|20)\d{2})\b[^\)\]]*[\)\]]")
_RELEASED_ON = re.compile(r"\bReleased on:\s*(\d{4}-\d{2}-\d{2})")


def family(source: str) -> str:
    s = source.split(":")[0]
    return FAMILY.get(s) or FAMILY.get(s.split("-")[0]) or s


# ---------------------------------------------------------------- the station's own evidence
_PLAYED: dict[str, Any] = {"path": None, "rows": {}}


def first_played(key: str) -> date | None:
    """The day the station first scrobbled this very song (data/catalog_scrobbles.json), or None."""
    path = util.DATA_DIR / "catalog_scrobbles.json"
    if _PLAYED["path"] != path:
        data = util.read_json(path, {}) or {}
        _PLAYED.update(path=path, rows=((data.get("scrobbles") or {}).get("tracks") or {}))
    row = _PLAYED["rows"].get(key)
    try:
        return datetime.fromtimestamp(int(row[0]), tz=UTC).date() if row and int(row[0]) > 0 else None
    except (TypeError, ValueError, IndexError, OverflowError, OSError):
        return None


def latest_possible(key: str) -> date | None:
    """A release date after this day is wrong: the station had already played the song."""
    when = first_played(key)
    return when + timedelta(days=PLAYED_GRACE) if when else None


# ---------------------------------------------------------------- the scan: a day for every song that may be new
def load_scan() -> dict[str, dict]:
    return read_versioned(util.CACHE_DIR / SCAN_FILE, SCAN_VERSION, {}).get("rows") or {}


def _save_scan(rows: dict[str, dict], cfg: dict) -> None:
    from .resolve import prune_cache
    keep = int((cfg.get("resolve") or {}).get("cache_keep_days", 120))
    write_versioned(util.CACHE_DIR / SCAN_FILE, SCAN_VERSION, {"rows": prune_cache(rows, date.today(), keep)})


def youtube_dates(yt, video_id: str) -> dict[str, str]:
    """What YouTube Music states for an audio track: the label's original release date when the description carries it
    ("youtube-released"), and the day the upload was published ("ytmusic-date", a weak hint)."""
    try:
        song = yt.get_song(video_id) or {}
    except Exception as exc:  # noqa: BLE001
        log.debug("ytmusic song %s failed: %s", video_id, exc)
        return {}
    micro = (song.get("microformat") or {}).get("microformatDataRenderer") or {}
    out: dict[str, str] = {}
    m = _RELEASED_ON.search(f"{micro.get('description') or ''}\n{(song.get('videoDetails') or {}).get('shortDescription') or ''}")
    if m and iso_start(m.group(1)) and m.group(1) > "1900":
        out["youtube-released"] = m.group(1)
    for k in ("publishDate", "uploadDate"):
        d = str(micro.get(k) or "")[:10]
        if iso_start(d) and d > "1970-01-02":        # the Unix epoch is YouTube's "no date"
            out["ytmusic-date"] = d
            break
    return out


def may_be_recent(it: Item, entry: dict | None, today: date, days: int = 365) -> bool:
    """Could this song have come out in the last `days`? By the newest year anyone gives it; unknown means maybe."""
    since = (today - timedelta(days=days)).year
    last = latest_possible(it.key)
    if last and last.year < since:
        return False
    found = [y for y in ((entry or {}).get("found") or {}).values() if y]
    years = found or [s.year for s in (iso_start(x) for x in it.stated.values()) if s] or [int(y) for y in (it.stated_year, (it.youtube or {}).get("year")) if str(y or "").isdigit()]
    return not years or max(years) >= since


def scan(items: list[Item], cfg: dict, http, deadline: Deadline | None = None, yt=None, today: date | None = None) -> int:
    """Ask Deezer and YouTube Music for the day of every song here that may be recent and is not settled yet, a few at
    a time (neither costs API quota), newest sightings first as given. Remembered in data/cache/release_dates.json."""
    from . import years
    today = today or date.today()
    deadline = deadline or Deadline(None)
    rcfg = cfg.get("recency") or {}
    cap, workers = int(rcfg.get("scans_per_run", 900) or 0), max(1, int(rcfg.get("workers", 4) or 1))
    rows, entries = load_scan(), years._load_cache()
    today_s, retry = today.isoformat(), (today - timedelta(days=RETRY_DAYS)).isoformat()
    todo: list[Item] = []
    for it in items:
        row = rows.get(it.key)
        if row:
            row["seen"] = today_s
        if it.kind != "track" or not may_be_recent(it, entries.get(it.key), today):
            continue
        vid = (it.youtube or {}).get("videoId")
        dated = row and any(len(d) == 10 for s, d in row["dates"].items() if s not in WEAK)
        if row and row.get("video") == vid and (dated or row["at"] > retry):
            continue
        todo.append(it)
    todo = todo[:cap]
    client = yt
    if todo and client is None and (cfg.get("resolve") or {}).get("youtube_music", True):
        from .resolve import ytmusic
        try:
            client = ytmusic(cfg)
        except Exception as exc:  # noqa: BLE001 — no client, no "Released on": Deezer alone still dates most songs
            log.warning("release dates: YouTube Music is not available (%s)", exc)

    def ask(it: Item) -> dict:
        title = years.lookup_title(it)
        when, isrc = years.deezer_lookup(http, it.artist, title)
        vid = (it.youtube or {}).get("videoId")
        dates = {"deezer": when} if when else {}
        if client and vid and (it.youtube or {}).get("videoType") == "MUSIC_VIDEO_TYPE_ATV":     # a video's dates are the video's
            dates.update(youtube_dates(client, vid))
        return {"at": today_s, "seen": today_s, "dates": dates, "isrc": isrc, "video": vid}

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n in range(0, len(todo), workers * 5):
            if deadline.expired:
                break
            part = todo[n:n + workers * 5]
            for it, row in zip(part, pool.map(ask, part), strict=True):
                rows[it.key] = row
                done += 1
    _save_scan(rows, cfg)
    log.info("release dates: %d songs asked for their day (Deezer, YouTube Music), %d left for the next run; %d remembered", done, len(todo) - done, len(rows))
    return done


# ---------------------------------------------------------------- the verdict
def evidence(it: Item, entry: dict | None, row: dict | None) -> dict[str, str]:
    """Every stated release date by source, partial ones included. Sightings are not here: nobody stated them."""
    out = dict(it.stated)
    for src, iso in [*((row or {}).get("dates") or {}).items(), *((entry or {}).get("dates") or {}).items()]:
        out[src] = earliest_iso([out.get(src), iso]) or iso
    return out


def pick(dates: dict[str, str], year: int, last: date) -> tuple[str | None, str, str]:
    """(the official date inside `year`, whose it is, how sure): the earliest release, and among the days stated for
    that release (AGREE_DAYS) the one most catalogues name. `last`: nothing after this day can be right."""
    pool = {s: d for s, d in dates.items() if (start := iso_start(d)) and start.year == year and start <= last}
    strong = {s: d for s, d in pool.items() if s not in WEAK} or pool
    first = earliest_iso(strong.values())
    if not first:
        return None, "", "low"
    if len(first) < 10:
        return first, next(family(s) for s, d in strong.items() if d == first), "medium"
    start = iso_start(first)
    near = {s: d for s, d in strong.items() if len(d) == 10 and (iso_start(d) - start).days <= AGREE_DAYS}
    votes: dict[str, set[str]] = {}
    for s, d in near.items():
        votes.setdefault(d, set()).add(family(s))
    rank = lambda fams: min((ORDER.index(f) if f in ORDER else len(ORDER)) for f in fams)   # noqa: E731
    best = min(votes, key=lambda d: (-len(votes[d]), rank(votes[d]), d))
    fams = {family(s) for s in near}
    who = min(votes[best], key=lambda f: (ORDER.index(f) if f in ORDER else len(ORDER), f))
    if all(s in WEAK for s in near):
        return best, who, "low"
    return best, who, "high" if len(fams) > 1 or "musicbrainz" in fams else "medium"


def settle(items: list[Item], today: date | None = None) -> None:
    """Give every item its official date: `released` ("2026-12-18", or as much of it as anyone knows), whose word it is,
    how sure, and why it is doubted. Run after years.verify_years; `released` always lies in `year`, and an item with
    no year has no date."""
    from . import years
    today = today or date.today()
    rows, entries = load_scan(), years._load_cache()
    for it in items:
        entry, row = entries.get(it.key), rows.get(it.key)
        dates = evidence(it, entry, row)
        last = min(today, latest_possible(it.key) or today)
        it.released, it.released_source, it.released_confidence, it.date_doubt = None, None, None, None
        if it.year is None and it.year_source is None:      # not verified (years.py did not run): the stated date, when there is one
            first = earliest_iso(d for d in dates.values() if (s := iso_start(d)) and s <= last)
            it.year = int(first[:4]) if first else None
        if it.year is None:
            continue
        iso, who, conf = pick(dates, it.year, last)
        if iso is None:
            iso, who, conf = str(it.year), "", "medium" if it.year_confidence in (None, "high", "medium") else "low"
        isrc = years.isrc_year((row or {}).get("isrc") or (entry or {}).get("isrc"))
        if it.year_source == "ytmusic-date":
            it.date_doubt = "only the upload's own date"
        if isrc and it.year - isrc >= ISRC_LAG:
            it.date_doubt = f"its ISRC was assigned in {isrc}"
        elif isrc and isrc - it.year >= ISRC_LAG and years._own_recording(it.display_title):
            it.date_doubt = f"a remix whose ISRC was only assigned in {isrc}: {it.year} may be the original's year"
        recorded = [int(y) for y in _RECORDED.findall(it.display_title)]
        if recorded and it.year - min(recorded) >= ARCHIVE_YEARS:
            it.date_doubt = f"its title says {min(recorded)}"
        if it.date_doubt:
            conf = it.year_confidence = "low"
        it.released, it.released_source, it.released_confidence = iso, NAME.get(who, who) or None, conf
        it.date_checked = bool(row or entry or len({family(s) for s in dates}) > 1)


def start_of(it: Item) -> date | None:
    """The first day the official date allows: what the feed sorts by ("2026" sorts as 1 January)."""
    return iso_start(it.released)


def is_settled(it: Item, today: date, recent_days: int = 365) -> bool:
    """May this song be placed by its date? An older one needs its year; one that claims to be recent needs at least a
    month, a date that was checked, that nothing doubts, and that is not the day a reissue came out."""
    start = start_of(it)
    if not start or start > today:
        return False
    if (today - start).days > recent_days:
        return True
    return len(it.released) > 4 and it.date_checked and not it.date_doubt and it.released_confidence != "low"
