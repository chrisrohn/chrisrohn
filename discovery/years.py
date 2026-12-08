"""Original release year verification, built on identifiers rather than title matching.

Why: text-searching MusicBrainz for "artist + title" is brittle (credit variants, punctuation, feat. noise) and was
the weak link in filing songs into the right year playlist. This module identifies the *recording* first and then
asks the catalogues for the earliest date that recording (or its ISRC) was ever released:

    1. ListenBrainz metadata lookup  – MetaBrainz's own fuzzy matcher → recording MBID          (free, no key)
    2. MusicBrainz recording by MBID – first-release-date + every release's release-group date  (free, 1 req/s)
       fallback 1b: MusicBrainz text search when ListenBrainz has no mapping
    3. Deezer                        – matching track → ISRC + album date; MusicBrainz ISRC lookup → earliest date
       the ISRC itself also encodes a registration year (weak hint)                              (free, no key)
    4. Discogs master release year   – masters represent the original issue; needs DISCOGS_TOKEN  (free account)
    5. iTunes Search API             – earliest release date of a matching song                   (free, ~20/min)
    6. the source's own release date (Bandcamp / ListenBrainz / KEXP album date) or the year the YouTube Music
       artist page states for the release, then the YouTube album year
    7. still no date from any catalogue or store: the release date YouTube Music states for the upload itself
       (ytmusicapi's song metadata, the date on the song page; no API quota), a weak hint, asked for only then
       and only for a song with a YouTube match, a bounded batch a run (`resolve.max_ytmusic_date_lookups_per_run`)

Every year found is kept as evidence; the earliest year from the most trusted tier wins. A blog-post or channel
upload date is never a release date.

Bounds and corroboration (what keeps a card out of the wrong year playlist):

  * never later than the song is known to be out: a card in the feed has been released, so no year after today's,
    nor after the day it was first heard on the radio or read about (`ceiling`). A song only catalogued under a
    coming album ("2027") is dated the year it is out ("out before its catalogued release");
  * MusicBrainz releases count by status: bootlegs, pseudo-releases and cancelled releases never date a song while an
    official (or promotional) release of it is known;
  * a year is "high" (✓) only when an identified recording or two independent catalogues say so: the source's own
    date, the YouTube Music year, the YouTube album and the upload's date all describe the one product in hand, so
    together they are one witness, never two;
  * every card carries `year_check`: "pending" (no catalogue has been asked yet), "unverified" (only that product
    says so, for an older year), "conflict" (a catalogue, a store or the upload itself dates the song earlier than
    the year chosen, further back than the single-before-the-album window) or "" — the site asks before filing
    anything but "" (site/src/yearcheck.js).

Reissues (a "2026 Remaster", a "50th Anniversary Edition", a "Super Deluxe" box) arrive dated the day the reissue came
out, and every store and source date describes that product, not the song. A song whose title, release or YouTube
album says so is looked up first, under its base title ("Don't Argue", not "Don't Argue (7" Version, 2026
Remaster)"), through the whole chain; any year at or after the reissue is discarded, an "Nth Anniversary" edition
dates itself (reissue year − N), and when nothing older is known the year stays None ("reissue") so the site asks
instead of filing a 1987 song under this year. A deluxe / expanded edition is a weaker hint (bonus tracks are new):
an older catalogue year wins, else the edition's year stands. When nothing anywhere says when a song came out, `year` stays None and the site
asks you to pick instead of silently filing under this year.
"""
from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date

from .editions import YEAR_FREE, edition_of, same_recording
from .models import Item
from .util import CACHE_DIR, Deadline, format_title, item_key, log, norm, read_json, split_artists, write_json

YEAR_CACHE = CACHE_DIR / "years.json"
CACHE_VERSION = 2
# how the catalogue's titles were matched to ours (entry["m"]): 2 = the same recording only (editions.same_recording) —
# under 1, a prefix match let "Song (X Remix)" take the original's year and "Song" a remix's. A remix, live take or
# other recording of its own is asked again when its entry is older; nothing is moved between year playlists on an
# older entry (discovery/cleanup.py).
MATCH_VERSION = 6   # 6: MusicBrainz bootlegs / pseudo-releases / cancelled releases never date a song beside an official one
                    # 5: every recording of the song is searched too, not only the identified one (single vs album version)
                    # 3: a MusicBrainz text search alone is cross-checked (Deezer, Discogs, iTunes); ListenBrainz with its token.
                    # 4: a remix or live take dated by its own releases, never its release group's first date; a Discogs
                    #    master counted only when its tracklist holds the track
# a store's date up to this many years before the catalogue's earliest is the same song's earlier release (the single
# before the album it is on) and wins; further back it is more likely another song of the same name, and loses
EARLIER_RELEASE_YEARS = 2
FLUSH_EVERY = 25   # lookups between cache writes, so a killed job keeps what it already found
MB = "https://musicbrainz.org/ws/2"
LB_LOOKUP = "https://api.listenbrainz.org/1/metadata/lookup/"
DEEZER = "https://api.deezer.com"
DISCOGS = "https://api.discogs.com/database/search"
ITUNES = "https://itunes.apple.com/search"
_EXCLUDE_RG = {"compilation", "live", "dj-mix", "remix", "mixtape/street"}
# MusicBrainz release statuses: a bootleg or a pseudo-release (a translated tracklist) is never the song's first
# release while an official or promotional one is known; a cancelled release never came out at all
_NEVER_STATUS = {"cancelled"}
_UNOFFICIAL_STATUS = {"bootleg", "pseudo-release"}
_ISRC_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}(\d{2})\d{5}$")

# evidence tiers: 3 = recording-level catalogue fact, 2 = store/source date, 1 = weak hint
TRUST = {"musicbrainz": 3, "musicbrainz-search": 3, "musicbrainz-isrc": 3, "discogs": 3,
         "deezer": 2, "itunes": 2, "anniversary": 2, "release-date": 2, "ytmusic-year": 2, "pre-release": 2,
         "isrc": 1, "youtube": 1, "ytmusic-date": 1, "feed-date": 0}
LABEL = {"musicbrainz": "MusicBrainz recording", "musicbrainz-search": "MusicBrainz search", "musicbrainz-isrc": "MusicBrainz via ISRC",
         "discogs": "Discogs master", "deezer": "Deezer", "itunes": "Apple Music", "release-date": "source release date",
         "ytmusic-year": "YouTube Music release year", "isrc": "ISRC registration year", "youtube": "YouTube album",
         "ytmusic-date": "YouTube Music release date", "feed-date": "blog post date",
         "anniversary": "anniversary edition", "pre-release": "out before its catalogued release"}
_UGC = "MUSIC_VIDEO_TYPE_UGC"   # a fan upload: its date says when it was uploaded, never when the song came out


@dataclass
class Evidence:
    year: int
    source: str
    note: str = ""          # "reissue": the year of the reissue itself, shown but never filed under

    @property
    def trust(self) -> int:
        return TRUST.get(self.source, 0)


def year_of(d) -> int | None:
    s = str(d or "")[:4]
    return int(s) if s.isdigit() and 1900 < int(s) < 2100 else None


def _names(artist: str) -> set[str]:
    return {norm(artist)} | {norm(x) for x in split_artists(artist)}


def _artist_ok(candidate: str | None, ours: set[str]) -> bool:
    c = norm(candidate)
    if not c:
        return False
    cand = {c} | {norm(x) for x in split_artists(candidate or "")}
    return bool(cand & ours) or any(o and (o in c or c in o) for o in ours)


def _title_ok(candidate: str | None, ours: str) -> bool:
    """The catalogue's title names our recording: the same song and the same take (editions.same_recording) — a
    remix only matches that remix, the original (and its radio edit or extended mix) only the original."""
    return same_recording(candidate, ours)


def _own_recording(title: str | None) -> str:
    """The edition a title is when it is a recording of its own (remix, live…), whose year is its own; "" otherwise."""
    ed = edition_of(title)["edition"]
    return ed if ed in YEAR_FREE else ""


# ---------------------------------------------------------------- 0. reissues
# strong: the product is a reissue of older music; weak: a deluxe / expanded edition (bonus tracks can be new)
_STRONG_RE = re.compile(
    r"\b(re-?master(?:ed)?|re-?issue[sd]?|re-?release[sd]?|\d{1,3}(?:st|nd|rd|th)[ -]anniversary|anniversary (?:edition|version|"
    r"deluxe|remaster|reissue|box)|super deluxe|legacy edition|collector'?s edition|definitive edition|centenary edition|"
    r"(?:19|20)\d{2} (?:stereo |mono |new )?(?:mix|master))\b", re.I)
_WEAK_RE = re.compile(r"\b(deluxe|expanded|bonus tracks?|special edition|complete edition|extended edition)\b", re.I)
_TAG_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\s+(?:digital(?:ly)?\s+)?(?:re-?master(?:ed)?|(?:stereo |mono |new )?(?:mix|master))\b"
                          r"|\bre-?master(?:ed)?\s+(?:in\s+)?((?:19|20)\d{2})\b", re.I)
_ANNIV_RE = re.compile(r"\b(\d{1,3})(?:st|nd|rd|th)[ -]anniversary\b", re.I)
# a bracketed version note ("[2026 Remaster]", "(7\" Version, 2026 Remaster)", "[Single Edit 2]") or a dashed one
# ("- Remastered 2011"): what a reissue's title adds to the song's own
_VERSION_WORDS = (r"re-?master(?:ed)?|re-?issue|re-?release|anniversary|deluxe|expanded|edition|version|edit|mono|stereo|single|"
                  r"mix|bonus|\d+\s*(?:\"|''|inch|in\.)")
_VERSION_GROUP_RE = re.compile(r"\s*[\(\[][^\(\)\[\]]*\b(?:" + _VERSION_WORDS + r")[^\(\)\[\]]*[\)\]]", re.I)
_VERSION_DASH_RE = re.compile(r"\s+[-–—]\s+[^-–—]*\b(?:" + _VERSION_WORDS + r")\b[^-–—]*$", re.I)
# dates that describe the product in hand (the reissue), not the song
_PRODUCT = {"release-date", "ytmusic-year", "youtube", "ytmusic-date", "feed-date", "isrc"}
# what a card's year check says (feed.json `year_check`; site/src/yearcheck.js asks before filing anything but "")
PENDING, UNVERIFIED, CONFLICT = "pending", "unverified", "conflict"


@dataclass
class Reissue:
    strength: str = ""                  # "strong" | "weak" | ""
    tag_years: tuple[int, ...] = ()     # "2011 Remaster" → 2011: the year of the remaster named in the title
    anniversary: int | None = None      # "50th Anniversary Edition" → 50


def _texts(it: Item) -> list[str]:
    return [t for t in (it.title, it.release, (it.youtube or {}).get("album")) if t]


def reissue_info(it: Item) -> Reissue:
    """Does the title, the release or the YouTube album say this is a remaster / reissue / anniversary edition?"""
    return reissue_of(_texts(it))


def reissue_of(texts) -> Reissue:
    blob = " · ".join(t for t in texts if t)
    if _STRONG_RE.search(blob):
        tags = sorted({int(a or b) for m in _TAG_YEAR_RE.finditer(blob) for a, b in [m.groups()]})
        ann = [int(m.group(1)) for m in _ANNIV_RE.finditer(blob) if 0 < int(m.group(1)) < 150]
        return Reissue("strong", tuple(tags), max(ann) if ann else None)
    if _WEAK_RE.search(blob):
        return Reissue("weak")
    return Reissue()


def base_title(title: str) -> str:
    """The song's own title, without a reissue's version notes: what the catalogues file the original under."""
    s = str(title or "")
    for _ in range(4):
        t = _VERSION_DASH_RE.sub("", _VERSION_GROUP_RE.sub("", s)).strip()
        if t == s:
            break
        s = t
    return s or str(title or "")


def _reissue_cut(ev: list[Evidence], ri: Reissue) -> tuple[int | None, int | None]:
    """(the reissue's own year, the year from which evidence describes the reissue rather than the song)."""
    product = [e.year for e in ev if e.source in _PRODUCT]
    issued = max(product) if product else (max(ri.tag_years) if ri.tag_years else None)
    cuts = [y for y in (*ri.tag_years, issued) if y]
    return issued, (min(cuts) if cuts else None)


# ---------------------------------------------------------------- 1. identify the recording
_LB_WARNINGS = [0]


def lb_identify(http, artist: str, title: str) -> tuple[dict | None, str]:
    """ListenBrainz's mbid-mapping: fuzzy artist + recording → MusicBrainz ids.

    Returns (mapping or None, status) where status is one of "matched", "nomatch", "rejected:<what LB returned>",
    or "http <code>: <body>" — the status is kept in the year cache so a silent failure is visible in data/cache/years.json.
    """
    import requests

    # ListenBrainz's metadata lookup takes a user token since 2026: every unsigned request came back 401 (35,841 of
    # 36,552 cached lookups), so the identified-recording link never ran. Without LISTENBRAINZ_TOKEN it is skipped.
    token = os.environ.get("LISTENBRAINZ_TOKEN", "").strip()
    if not token:
        return None, "no token"
    headers = {"Authorization": f"Token {token}"}
    attempts = [{"artist_name": artist, "recording_name": title, "metadata": "true", "inc": "release"},
                {"artist_name": artist, "recording_name": title}]            # plain form if the metadata options are refused
    data, status = None, "nomatch"
    for params in attempts:
        try:
            data = http.get(LB_LOOKUP, params=params, headers=headers)
            break
        except requests.HTTPError as exc:
            resp = exc.response
            status = f"http {resp.status_code if resp is not None else '?'}: {(resp.text if resp is not None else str(exc))[:160]}"
            if resp is not None and resp.status_code == 400 and params is attempts[0]:
                continue
            data = None
            break
        except Exception as exc:  # noqa: BLE001
            status = f"error: {str(exc)[:160]}"
            data = None
            break
    if data is None or not isinstance(data, dict) or not data.get("recording_mbid"):
        if status.startswith(("http", "error")) and _LB_WARNINGS[0] < 5:
            _LB_WARNINGS[0] += 1
            log.warning("ListenBrainz lookup failed for %s – %s: %s", artist, title, status)
        return None, status if data is None else "nomatch"
    # the mapper is fuzzy on purpose; make sure it didn't wander to a different artist or a different song
    if not _artist_ok(data.get("artist_credit_name"), _names(artist)) or not _title_ok(data.get("recording_name"), title):
        return None, f"rejected: {data.get('artist_credit_name')} – {data.get('recording_name')}"
    return data, "matched"


# ---------------------------------------------------------------- 2. MusicBrainz dates for a recording
def _earliest_from_releases(rec: dict, own: str = "") -> int | None:
    """The earliest release of a recording, compilations and DJ mixes left out — and live albums and remix releases
    too, unless the recording is itself a live take or a remix (`own`): a remix's year is the remix release's."""
    exclude = _EXCLUDE_RG - ({"live"} if own == "live" else {"remix"} if own == "remix" else set())
    official: list[int] = []
    unofficial: list[int] = []
    for rel in rec.get("releases") or []:
        rg = rel.get("release-group") or {}
        if {str(x).lower() for x in (rg.get("secondary-types") or [])} & exclude:
            continue
        status = str(rel.get("status") or "").lower()
        if status in _NEVER_STATUS:
            continue
        bucket = unofficial if status in _UNOFFICIAL_STATUS else official
        # a release group's first date is the group's, not this recording's: a 2023 remix added to a new edition of the
        # 2007 single sits in a group first released in 2007 (Armand Van Helden "I Want Your Soul (Prospa Remix)" came
        # back 2007). A take of its own is dated by its releases alone; the original also by its group's first issue.
        # A bootleg's group date is the bootleg's own, never more.
        for d in ((rel.get("date"),) if own or bucket is unofficial else (rel.get("date"), rg.get("first-release-date"))):
            y = year_of(d)
            if y:
                bucket.append(y)
    if official or unofficial:
        return min(official or unofficial)          # a bootleg dates a song only when nothing official is known
    return year_of(rec.get("first-release-date"))   # only compilations / undated releases: still a real floor


def mb_recording(http, mbid: str, own: str = "") -> tuple[int | None, list[str]]:
    """Earliest release year of a MusicBrainz recording plus its ISRCs."""
    try:
        rec = http.get(f"{MB}/recording/{mbid}", params={"fmt": "json", "inc": "isrcs+releases+release-groups"})
    except Exception as exc:  # noqa: BLE001
        log.debug("MB recording %s failed: %s", mbid, exc)
        return None, []
    return _earliest_from_releases(rec, own), [i for i in (rec.get("isrcs") or []) if isinstance(i, str)]


def mb_search_year(http, artist: str, title: str) -> int | None:
    """Fallback when ListenBrainz has no mapping: MusicBrainz text search, strict artist + title match."""
    q = f'recording:"{_lucene(title)}" AND artist:"{_lucene(artist)}"'
    try:
        data = http.get(f"{MB}/recording/", params={"query": q, "fmt": "json", "limit": 15})
    except Exception as exc:  # noqa: BLE001
        log.debug("MB search failed for %s – %s: %s", artist, title, exc)
        return None
    ours, own = _names(artist), _own_recording(title)
    years = []
    for rec in data.get("recordings") or []:
        if not _title_ok(rec.get("title"), title):
            continue
        credits = rec.get("artist-credit") or []
        names = {norm(c.get("name") or (c.get("artist") or {}).get("name")) for c in credits if isinstance(c, dict)}
        if not (names & ours):
            continue
        y = _earliest_from_releases(rec, own)
        if y:
            years.append(y)
    return min(years) if years else None


def mb_isrc_year(http, isrc: str, own: str = "") -> int | None:
    try:
        data = http.get(f"{MB}/isrc/{isrc}", params={"fmt": "json", "inc": "releases+release-groups"})
    except Exception as exc:  # noqa: BLE001
        log.debug("MB isrc %s failed: %s", isrc, exc)
        return None
    years = [y for y in (_earliest_from_releases(r, own) for r in data.get("recordings") or []) if y]
    return min(years) if years else None


def _lucene(s: str) -> str:
    return str(s).replace("\\", " ").replace('"', " ").strip()


# ---------------------------------------------------------------- 3. Deezer: ISRC + album date
def deezer_lookup(http, artist: str, title: str) -> tuple[int | None, str | None]:
    """(earliest non-compilation album year on Deezer, ISRC of the matched track)."""
    try:
        data = http.get(f"{DEEZER}/search", params={"q": f'artist:"{artist}" track:"{title}"', "limit": 10})
    except Exception as exc:  # noqa: BLE001
        log.debug("deezer search failed for %s – %s: %s", artist, title, exc)
        return None, None
    ours = _names(artist)
    years: list[int] = []
    isrc: str | None = None
    for tr in (data.get("data") or [])[:10]:
        # the full title, which names the take ("Song (X Remix)"); the short one ("Song") only for an original
        if not (_title_ok(tr.get("title"), title) or (not _own_recording(title) and not _own_recording(tr.get("title")) and _title_ok(tr.get("title_short"), title))):
            continue
        if not _artist_ok((tr.get("artist") or {}).get("name"), ours):
            continue
        if not isrc and tr.get("id"):
            try:
                full = http.get(f"{DEEZER}/track/{tr['id']}")
                isrc = full.get("isrc") or None
                y = year_of(full.get("release_date"))
                if y:
                    years.append(y)
            except Exception:  # noqa: BLE001
                pass
        aid = (tr.get("album") or {}).get("id")
        if aid:
            try:
                album = http.get(f"{DEEZER}/album/{aid}")
                if (album.get("record_type") or "").lower() != "compile":
                    y = year_of(album.get("release_date"))
                    if y:
                        years.append(y)
            except Exception:  # noqa: BLE001
                pass
        if len(years) >= 4:
            break
    return (min(years) if years else None), isrc


def isrc_year(isrc: str | None) -> int | None:
    """ISRCs carry the two-digit year the recording was registered (positions 6–7)."""
    m = _ISRC_RE.match((isrc or "").replace("-", "").upper())
    if not m:
        return None
    yy = int(m.group(1))
    y = 2000 + yy if yy <= date.today().year % 100 else 1900 + yy
    return y if 1940 < y <= date.today().year else None


# ---------------------------------------------------------------- 4. Discogs master year
DISCOGS_SITE = "https://www.discogs.com"
DISCOGS_API = "https://api.discogs.com"
DISCOGS_CHECKS = 4    # masters whose tracklist is read to confirm the track is on them (1 request each, 60 a minute)


def discogs_master(http, artist: str, title: str, token: str) -> tuple[int | None, str | None]:
    """(earliest master year, the discogs.com page of that master). The page is kept with the year: Discogs' API terms
    ask for "Data provided by Discogs" with a link to it wherever the year is shown. The token goes in the header the
    API documents, not the URL."""
    try:
        data = http.get(DISCOGS, params={"artist": artist, "track": title, "type": "master", "per_page": 8},
                        headers={"Authorization": f"Discogs token={token}"})
    except Exception as exc:  # noqa: BLE001
        log.debug("discogs failed for %s – %s: %s", artist, title, exc)
        return None, None
    ours = _names(artist)
    best: tuple[int, str | None] | None = None
    checked = 0
    # the search matches tracks loosely ("Live Again" found a 2007 Chemical Brothers master without it): a master
    # counts only once its own tracklist holds this very take (same_recording), read from the master itself
    for r in sorted(data.get("results") or [], key=lambda r: year_of(r.get("year")) or 9999):
        head = (r.get("title") or "").split(" - ", 1)[0]
        y = year_of(r.get("year"))
        if not y or not _artist_ok(head, ours) or (best and y >= best[0]) or not r.get("id") or checked >= DISCOGS_CHECKS:
            continue
        checked += 1
        try:
            master = http.get(f"{DISCOGS_API}/masters/{r['id']}", headers={"Authorization": f"Discogs token={token}"})
        except Exception as exc:  # noqa: BLE001
            log.debug("discogs master %s failed: %s", r.get("id"), exc)
            continue
        if not any(_title_ok(t.get("title"), title) for t in (master or {}).get("tracklist") or [] if isinstance(t, dict)):
            continue
        uri = r.get("uri") or ""
        best = (y, (DISCOGS_SITE + uri) if uri.startswith("/") else (uri if uri.startswith("https://") else None))
        break   # sorted by year: the first confirmed master is the earliest
    return best if best else (None, None)


def discogs_year(http, artist: str, title: str, token: str) -> int | None:
    return discogs_master(http, artist, title, token)[0]


# ---------------------------------------------------------------- 5. iTunes
def itunes_year(http, artist: str, title: str) -> int | None:
    try:
        data = http.get(ITUNES, params={"term": f"{artist} {title}", "entity": "song", "media": "music", "limit": 10})
    except Exception as exc:  # noqa: BLE001
        log.debug("itunes failed for %s – %s: %s", artist, title, exc)
        return None
    ours = _names(artist)
    years = [year_of(tr.get("releaseDate")) for tr in data.get("results") or []
             if _title_ok(tr.get("trackName"), title) and _artist_ok(tr.get("artistName"), ours)]
    years = [y for y in years if y]
    return min(years) if years else None


# ---------------------------------------------------------------- orchestration
def lookup_track(http, artist: str, title: str, cfg: dict, reissue: bool = False) -> dict:
    """Run the catalogue chain for one recording. Returns a cache entry with every year found.

    reissue=True (a remaster / reissue / deluxe edition, looked up under its base title): a catalogue answer may be
    the reissue itself, so every link of the chain is asked — MusicBrainz search beside the mapped recording (a
    remaster can sit on a recording of its own), Deezer, the ISRC, Discogs masters and iTunes — whatever `year_chain`
    says, and the earliest original wins in decide()."""
    rcfg = cfg.get("resolve") or {}
    own = _own_recording(title)
    entry: dict = {"v": CACHE_VERSION, "m": MATCH_VERSION, "found": {}, "q": title}
    if reissue:
        entry["reissue"] = 1
    if own:
        entry["own"] = own          # a remix / live take: dated as itself, never by the original
    lb, entry["lb"] = lb_identify(http, artist, title)
    isrcs: list[str] = []
    if lb:
        entry["mbid"] = lb["recording_mbid"]
        y, isrcs = mb_recording(http, lb["recording_mbid"], own)
        if y:
            entry["found"]["musicbrainz"] = y
        lb_year = year_of(((lb.get("metadata") or {}).get("release") or {}).get("year"))
        if lb_year and not y:
            entry["found"]["musicbrainz"] = lb_year
    # always every recording of the song as well, not only the one ListenBrainz identified: MusicBrainz files a single
    # and the album version as separate recordings, and the identified one is whichever the upload is. Röyksopp's
    # "Running To The Sea" upload is the 2014 album's (ISRC GBW2314…), so its recording said 2014 and Deezer's album
    # track agreed, while the song came out as a single in 2012. The text search takes the earliest of every
    # recording with this title by this artist (the same take only: never a remix or live take of it).
    y = mb_search_year(http, artist, title)
    if y:
        entry["found"]["musicbrainz-search"] = y

    # a MusicBrainz text search alone is a match on words, not an identified recording: it is cross-checked by the rest
    # of the chain, so one catalogue agreeing makes it strong and one disagreeing shows the doubt
    need_more = reissue or not any(k in _RECORDING_LEVEL for k in entry["found"])
    # Deezer is always asked (fast, and it often knows the single a catalogue files under the album's year): the
    # earliest release of the song wins, not the album's (decide: EARLIER_RELEASE_YEARS)
    if need_more or rcfg.get("always_cross_check", True):
        dz_year, isrc = deezer_lookup(http, artist, title)
        if dz_year:
            entry["found"]["deezer"] = dz_year
        if isrc and isrc not in isrcs:
            isrcs.append(isrc)
    for isrc in isrcs[:2]:
        if need_more and "musicbrainz-isrc" not in entry["found"]:
            y = mb_isrc_year(http, isrc, own)
            if y:
                entry["found"]["musicbrainz-isrc"] = y
        iy = isrc_year(isrc)
        if iy:
            entry["found"]["isrc"] = min(iy, entry["found"].get("isrc", iy))
    if isrcs:
        entry["isrc"] = isrcs[0]
    need_more = reissue or not any(k in _RECORDING_LEVEL for k in entry["found"])
    # "fast": stop here — Discogs (1 req/s) and iTunes (20 req/min) are the slow end of the chain, and the catalog has
    # thousands of tracks to get through; the YouTube Music album year covers what this leaves undated
    if rcfg.get("year_chain", "full") == "fast" and not reissue:
        entry["chain"] = "fast"
        return entry
    token = os.environ.get("DISCOGS_TOKEN", "").strip()
    if need_more and token and rcfg.get("discogs", True):
        y, page = discogs_master(http, artist, title, token)
        if y:
            entry["found"]["discogs"] = y
            if page:
                entry["discogs_url"] = page
    best = decide_found(entry["found"])[0]
    if reissue or not best or year_strength(entry["found"], best) != "strong":
        y = itunes_year(http, artist, title)
        if y:
            entry["found"]["itunes"] = y
    return entry


# ---------------------------------------------------------------- 7. YouTube Music's own release date (fallback)
def ytmusic_release_date(yt, video_id: str) -> str | None:
    """The release date YouTube Music states for an upload (the song page's date: for the audio track the release
    date of the record, for an official video its publish date), as YYYY-MM-DD, or None."""
    try:
        song = yt.get_song(video_id)
    except Exception as exc:  # noqa: BLE001
        log.debug("ytmusic song %s failed: %s", video_id, exc)
        return None
    micro = ((song or {}).get("microformat") or {}).get("microformatDataRenderer") or {}
    for key in ("publishDate", "uploadDate"):
        d = str(micro.get(key) or "")[:10]
        y = year_of(d)
        if y and y > 1970:          # "1969-12-31" / "1970-01-01" is YouTube's "no date" (the Unix epoch), never a release
            return d
    return None


def unsure(found: dict[str, int], it: Item) -> bool:
    """No catalogue or store date (trust 2 or better) anywhere: the year, if any, rests on a weak hint."""
    year, _source, _conf, ev = decide(found, it)
    return year is None or not any(e.trust >= 2 for e in ev)


def _ytdate_wanted(it: Item, entry: dict | None) -> bool:
    """Ask YouTube Music for the upload's date: the item has a match that is not a fan upload, and the cache does not
    already hold the answer for that very video (a re-resolved track gets its new upload's date)."""
    yt = it.youtube or {}
    if not yt.get("videoId") or yt.get("videoType") == _UGC:
        return False
    row = (entry or {}).get("ytdate") or {}
    return row.get("video") != yt["videoId"]


def ceiling(it: Item | None = None, today: date | None = None) -> int:
    """The latest year a card can carry: it is out (it plays), so not after this year, nor after the day it was heard
    on the radio, read about or uploaded (a sighting date)."""
    top = (today or date.today()).year
    if it is not None and it.release_date and it.date_kind != "release":
        top = min(top, it.release_date.year)
    return top


def _plausible(ev: list[Evidence], top: int | None = None) -> list[Evidence]:
    """A song in the feed or the playlists has come out: a year after `top` (this year, or the day it was first heard)
    is an announced album, a typo or another song."""
    top = top or date.today().year
    return [e for e in ev if e.year <= top]


def _pre_release(raw: list[Evidence], kept: list[Evidence], top: int) -> list[Evidence]:
    """Every date anyone has is after the song was demonstrably out: a single ahead of the album it is catalogued
    under. It came out by `top` and nothing knows an earlier release, so `top` it is."""
    if kept or not any(e.year > top and e.trust >= 2 for e in raw):
        return kept
    return [Evidence(top, "pre-release")]


def _family(source: str) -> str:
    """Which witness a source is: the catalogues each count once, and every date of the product in hand (the source's
    own date, the YouTube Music year, the YouTube album, the upload's date, its ISRC) is one witness together."""
    return _FAMILY.get(source) or ("product" if source in _PRODUCT else source)


def _confidence(best: Evidence, ev: list[Evidence], top: int) -> str:
    """high: an identified recording (MusicBrainz recording / ISRC, Discogs master) says this year, or two independent
    witnesses agree on it, or a store dates the single a year or two before the recording-level fact dates its album;
    medium: one catalogue or store says it, or the product dates the single a year or two before a catalogue dates
            the album, or (catalogues silent) the product says it is out this year;
    low: an older year only the product in hand says."""
    live = [e for e in ev if not e.note]
    found = {e.source: e.year for e in live}
    fams = {_family(e.source) for e in live if e.year == best.year and e.trust >= 1}
    if year_strength(found, best.year) == "strong" or len(fams) >= 2:
        return "high"
    if any(_family(e.source) != "product" and e.trust >= 2 for e in live if e.year == best.year):
        return "medium"
    # the single before the album: a catalogue knows the song from a year or two after the date the source or YouTube
    # Music gives the release in hand (the album it went on to), and nothing knows it from earlier
    if best.trust >= 2 and any(_family(e.source) != "product" and e.trust >= 3 and 0 < e.year - best.year <= EARLIER_RELEASE_YEARS for e in live):
        return "medium"
    if best.source in ("pre-release", "anniversary"):
        return "medium"
    return "medium" if best.year >= top and best.trust >= 1 else "low"


def _conflict(best: Evidence, ev: list[Evidence]) -> bool:
    """Something credible dates the song earlier than the year chosen, past what the rules can settle on their own:
    a catalogue or store with an earlier year (it was left out as further back than the single-before-the-album
    window, or as a lower tier), or the upload itself dated two years or more before it (the catalogues missed the
    first release, or matched another song of that name)."""
    for e in ev:
        if e.note or e.year >= best.year:
            continue
        fam = _family(e.source)
        if fam != "product" and e.trust >= 2:
            return True
        if fam == "product" and e.source not in ("isrc", "feed-date") and e.year <= best.year - 2:
            return True
    return False


def _earliest_release(best: Evidence, ev: list[Evidence]) -> Evidence:
    """The earliest release of the song, not of the album it is best known from: a store date (trust 2+) up to
    EARLIER_RELEASE_YEARS before the most trusted answer is the single that came out first, and wins."""
    earlier = [e for e in ev if e.trust >= 2 and best.year - EARLIER_RELEASE_YEARS <= e.year < best.year and not e.note]
    return min(earlier, key=lambda e: (e.year, -e.trust)) if earlier else best


def assess(found: dict[str, int], it: Item, today: date | None = None) -> tuple[int | None, str, str, list[Evidence], str]:
    """decide() plus the card's year check ("", UNVERIFIED or CONFLICT; PENDING is verify_years' to say)."""
    top = ceiling(it, today)
    raw = _evidence(found, it)
    ev = _pre_release(raw, _plausible(raw, top), top)
    ri = reissue_info(it)
    if ri.strength == "strong":
        year, source, conf, shown = _decide_reissue(ev, ri, top)
        kept = [e for e in shown if not e.note]
        best = next((e for e in kept if e.year == year and e.source == source), None)
        check = "" if best is None else CONFLICT if _conflict(best, kept) else ""
        return year, source, ("low" if check else conf), shown, check
    if not ev:
        return None, "unknown", "low", [], ""
    top_trust = max(e.trust for e in ev)
    best = min((e for e in ev if e.trust == top_trust), key=lambda e: e.year)
    if ri.strength == "weak":
        # a deluxe / expanded edition: a catalogue or store that knows the song from earlier is the original;
        # nothing earlier and the edition's year stands (a bonus track is new with it)
        older = [e for e in ev if e.trust >= 2 and e.year < best.year]
        if older:
            best = min(older, key=lambda e: (e.year, -e.trust))
    else:
        best = _earliest_release(best, ev)
    conf = _confidence(best, ev, top)
    check = CONFLICT if _conflict(best, ev) else UNVERIFIED if conf == "low" else ""
    return best.year, best.source, ("low" if check else conf), sorted(ev, key=lambda e: (-e.trust, e.year)), check


def decide(found: dict[str, int], it: Item, today: date | None = None) -> tuple[int | None, str, str, list[Evidence]]:
    """Pick the year: earliest year from the most trusted tier that has any evidence, pulled back to an earlier single
    (_earliest_release); never a year after the song was out (ceiling; a reissue: see _decide_reissue)."""
    return assess(found, it, today)[:4]


def _decide_reissue(ev: list[Evidence], ri: Reissue, top: int | None = None) -> tuple[int | None, str, str, list[Evidence]]:
    """A remaster / reissue / anniversary edition: every year at or after the reissue describes the reissue, so it is
    shown (noted "reissue") but never filed under. An anniversary edition dates itself. Of what is left, the earliest
    year of the most trusted tier wins; nothing left → None ("reissue"): the site asks instead of guessing."""
    top = top or date.today().year
    ev = _plausible(ev, top)
    issued, cut = _reissue_cut(ev, ri)
    kept = [e for e in ev if cut is None or e.year < cut]
    dropped = [Evidence(e.year, e.source, "reissue") for e in ev if cut is not None and e.year >= cut]
    if ri.anniversary and issued and issued - ri.anniversary > 1900:
        kept.append(Evidence(issued - ri.anniversary, "anniversary"))
    shown = sorted(kept, key=lambda e: (-e.trust, e.year)) + sorted(dropped, key=lambda e: (-e.trust, e.year))
    if not kept:
        return None, "reissue", "low", shown
    top_trust = max(e.trust for e in kept)
    best = _earliest_release(min((e for e in kept if e.trust == top_trust), key=lambda e: e.year), kept)
    return best.year, best.source, _confidence(best, kept, top), shown


def _evidence(found: dict[str, int], it: Item) -> list[Evidence]:
    ev = [Evidence(y, s) for s, y in found.items() if y]
    weak_date = it.release_date is not None and it.date_kind != "release"
    if it.release_date and not weak_date:
        ev.append(Evidence(it.release_date.year, "release-date"))
    if it.stated_year and not (it.release_date and not weak_date):
        ev.append(Evidence(it.stated_year, "ytmusic-year"))   # the artist page states the year of the single/album
    yt = year_of((it.youtube or {}).get("year"))
    if yt:
        ev.append(Evidence(yt, "youtube"))
    if it.release_date and weak_date and any(s.startswith("rss") for s in it.sources):
        ev.append(Evidence(it.release_date.year, "feed-date"))
    return ev


def _load_cache() -> dict:
    today_s = date.today().isoformat()
    cache: dict = read_json(YEAR_CACHE, {})
    for v in cache.values():          # rows written before the prune existed start their clock now
        if isinstance(v, dict):
            v.setdefault("seen", today_s)
    return cache


def _save_cache(cache: dict, cfg: dict) -> None:
    from .resolve import prune_cache
    keep_days = int((cfg.get("resolve") or {}).get("cache_keep_days", 120))
    write_json(YEAR_CACHE, prune_cache(cache, date.today(), keep_days), compact=True)


def _lookup_title(it: Item, ri: Reissue) -> str:
    """What the catalogues are asked for: the base title of a reissue, with the remix suffix, never "feat."."""
    title = base_title(it.title) if ri.strength else it.title
    return format_title(title, None, it.remixer, it.remix_kind)


def lookup_priority(it: Item, entry: dict | None, ri: Reissue) -> int | None:
    """Whether this card's recording needs a catalogue lookup, and how urgently (lower first); None: the cache answers.

    0  a reissue not yet looked up as one (its own dates are known to be wrong)
    1  never looked up: the card's year rests on the source and YouTube alone (year_check "pending")
    2  a remix or live take matched under older rules (it may carry the original's year)
    3  looked up under older rules: still usable, refreshed as time allows"""
    if it.kind != "track":
        return None
    if entry is None or entry.get("v") != CACHE_VERSION:
        return 0 if ri.strength == "strong" else 1
    if ri.strength and not entry.get("reissue"):
        return 0
    if entry.get("m") != MATCH_VERSION:
        return 2 if (it.remixer or _own_recording(_lookup_title(it, ri))) else 3
    return None


def run_lookups(jobs: list[tuple[str, str, str, bool]], cfg: dict, http, deadline: Deadline, cache: dict, on_done=None) -> tuple[int, int]:
    """Look up (key, artist, title, reissue) jobs a few at a time: each catalogue keeps its own pace (Http throttles
    every host on its own), so while one lookup waits on MusicBrainz' one request a second another is asking Deezer,
    Discogs or Apple. A job is only started before the deadline; results land in `cache` as they finish. Returns
    (looked up, left for later)."""
    rcfg = cfg.get("resolve") or {}
    workers = max(1, int(rcfg.get("year_workers", 4) or 1))
    lock = threading.Lock()
    done = [0]
    skipped = [0]

    def one(job):
        key, artist, title, reissue = job
        if deadline.expired:
            with lock:
                skipped[0] += 1
            return
        entry = lookup_track(http, artist, title, cfg, reissue=reissue)
        with lock:
            cache[key] = entry
            done[0] += 1
            if on_done:
                on_done(done[0])

    if workers == 1 or len(jobs) <= 1:
        for job in jobs:
            one(job)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="years") as pool:
            for f in [pool.submit(one, job) for job in jobs]:
                f.result()
    return done[0], skipped[0]


def prewarm(items: list[Item], cfg: dict, http, deadline: Deadline) -> threading.Thread | None:
    """Start looking up the candidates' years in the background while the build resolves their YouTube matches (the
    two never wait on each other: different hosts), so the day's cards find their years already in the cache when
    verify_years runs. The most urgent first (lookup_priority), up to `resolve.year_prewarm` lookups, until
    `deadline`. The caller joins the thread before verify_years reads the cache."""
    cap = int((cfg.get("resolve") or {}).get("year_prewarm", 400) or 0)
    if cap <= 0 or deadline.expired:
        return None
    cache = _load_cache()
    wanted: dict[str, tuple[tuple, Item]] = {}
    for n, it in enumerate(items):
        ri = reissue_info(it)
        pri = lookup_priority(it, cache.get(it.key), ri)
        if pri is not None and pri <= 2 and it.key not in wanted:
            wanted[it.key] = ((pri, n), it)       # the caller's order is the build's: the likeliest cards first
    jobs = [(it.key, it.artist, _lookup_title(it, reissue_info(it)), bool(reissue_info(it).strength))
            for _r, it in sorted(wanted.values(), key=lambda w: w[0])[:cap]]
    if not jobs:
        return None

    def work():
        try:
            looked, left = run_lookups(jobs, cfg, http, deadline, cache,
                                       on_done=lambda n: _save_cache(cache, cfg) if n % FLUSH_EVERY == 0 else None)
            _save_cache(cache, cfg)
            log.info("years: %d candidates looked up while YouTube resolved (%d left for after)", looked, left)
        except Exception as exc:  # noqa: BLE001 - a failed warm-up only leaves the work to verify_years
            log.warning("years: background lookups stopped: %s", exc)

    t = threading.Thread(target=work, name="years-prewarm", daemon=True)
    t.start()
    return t


def verify_years(items: list[Item], cfg: dict, http, deadline: Deadline | None = None, yt=None) -> dict:
    """Give every item its year and its year check (see the module docstring). `yt` is the YouTube Music client for the
    release-date fallback; when None it is opened on first need (and skipped when ytmusicapi is not installed).
    Returns the run's counts (looked up, left for later, cards pending / unverified / in conflict)."""
    rcfg = cfg.get("resolve") or {}
    budget = int(rcfg.get("max_year_lookups_per_run", 500))
    yt_budget = int(rcfg.get("max_ytmusic_date_lookups_per_run", 200) or 0) if rcfg.get("youtube_music", True) else 0
    deadline = deadline or Deadline(None)
    cache = _load_cache()
    today_s = date.today().isoformat()
    yt_looked = yt_found = 0
    yt_client = [yt]

    def client():
        if yt_client[0] is None:
            from .resolve import ytmusic
            try:
                yt_client[0] = ytmusic(cfg)
            except ImportError:
                log.warning("ytmusicapi not installed; no YouTube Music release dates for the undated tracks")
                yt_client[0] = False
        return yt_client[0] or None

    # what needs asking, most urgent first and by score within each; one lookup per recording
    infos = {id(i): reissue_info(i) for i in items}
    wanted: dict[str, tuple[tuple, Item]] = {}
    for it in items:
        pri = lookup_priority(it, cache.get(it.key), infos[id(it)])
        # undated cards before dated ones (they have nothing else), then by score
        rank = (pri, 0 if (it.release_date is None or it.date_kind != "release") and not it.stated_year else 1, -it.score)
        if pri is not None and (it.key not in wanted or rank < wanted[it.key][0]):
            wanted[it.key] = (rank, it)
    order = sorted(wanted.values(), key=lambda w: w[0])
    jobs = [(it.key, it.artist, _lookup_title(it, infos[id(it)]), bool(infos[id(it)].strength)) for _r, it in order[:budget]]
    over_budget = max(0, len(order) - budget)
    reissues = sum(1 for j in jobs if j[3])
    looked, skipped_deadline = run_lookups(jobs, cfg, http, deadline, cache,
                                           on_done=lambda n: _save_cache(cache, cfg) if n % FLUSH_EVERY == 0 else None)
    counts = {"looked": looked, "left": skipped_deadline + over_budget, PENDING: 0, UNVERIFIED: 0, CONFLICT: 0}
    for it in items:
        ri = infos[id(it)]
        entry = cache.get(it.key)
        if entry is not None:
            entry["seen"] = today_s
        current = entry is not None and entry.get("v") == CACHE_VERSION
        found = (entry or {}).get("found") or {} if current else {}
        # still unsure after the catalogues (this run's lookup or the cached one): the date YouTube Music states for the
        # upload is the last option, asked for once per video and kept with the entry
        # (never for a reissue: YouTube Music dates the reissue)
        if (current and it.kind == "track" and ri.strength != "strong" and unsure(found, it)
                and _ytdate_wanted(it, entry) and yt_looked < yt_budget and not deadline.expired and client() is not None):
            yt_looked += 1
            d = ytmusic_release_date(client(), it.youtube["videoId"])
            entry["ytdate"] = {"video": it.youtube["videoId"], "date": d}
            if yt_looked % FLUSH_EVERY == 0:
                _save_cache(cache, cfg)
        ytdate = (entry or {}).get("ytdate") or {}
        if ytdate.get("video") and ytdate.get("video") == (it.youtube or {}).get("videoId") and year_of(ytdate.get("date")):
            found = {**found, "ytmusic-date": year_of(ytdate["date"])}
            yt_found += 1
        year, source, conf, ev, check = assess(found, it)
        if not current and it.kind == "track":
            # no catalogue has been asked about this recording yet: whatever the source and YouTube say is a hint the
            # site checks before filing, never a verified year
            check = PENDING
            conf = "low"
            if year is None:
                source = "pending"
        # Discogs' API terms: "Data provided by Discogs", linked to its page, wherever a Discogs year is shown
        if (entry or {}).get("discogs_url") and any(e.source == "discogs" for e in ev):
            it.links["Data provided by Discogs"] = entry["discogs_url"]
        it.year, it.year_source, it.year_confidence, it.year_check = year, source, conf, check
        if check:
            counts[check] += 1
        it.year_evidence = [f"{LABEL.get(e.source, e.source)}: {e.year}" + (f" ({e.note})" if e.note else "") for e in ev]
        it.original_year = it.reissue_year = None
        stated = it.release_date.year if (it.release_date and it.date_kind == "release") else None
        product = max((e.year for e in ev if e.source in _PRODUCT), default=None)
        if ri.strength == "strong":
            it.reissue_year = _reissue_cut(ev, ri)[0] or product
            if year and it.reissue_year and year < it.reissue_year:
                it.original_year = year        # filed under the original; the badge names the reissue
        elif stated and year and year < stated - 1:
            it.original_year, it.reissue_year = year, stated   # the source announced a reissue; we found the original
        elif ri.strength == "weak" and year and product and year < product - 1:
            it.original_year, it.reissue_year = year, product  # a deluxe / expanded edition of an older record
        elif year and (yt := year_of((it.youtube or {}).get("year"))) and yt < year - 1:
            it.original_year = yt
    _save_cache(cache, cfg)
    if counts["left"]:
        log.warning("years: %d recordings left for the next run (time or lookup budget reached)", counts["left"])
    log.info("years: %d reissues looked up under their original title", reissues)
    log.info("years: %d recordings looked up this run (%d cached); %d asked YouTube Music for the upload's release date, %d dated by it",
             looked, len(cache), yt_looked, yt_found)
    log.info("years: of %d cards, %d not checked yet, %d dated by the upload alone, %d with sources that disagree — the site asks before filing those",
             len(items), counts[PENDING], counts[UNVERIFIED], counts[CONFLICT])
    return counts


def known_years(items: list[Item]) -> dict[str, int]:
    """The years the cache has already checked for these items (no requests): key → year, for every item whose entry
    is current and settles it (no year check left). build.split_fresh sorts the day's lanes by them."""
    cache = _load_cache()
    out: dict[str, int] = {}
    for it in items:
        entry = cache.get(it.key)
        if not entry or entry.get("v") != CACHE_VERSION or not entry.get("found"):
            continue
        year, _source, _conf, _ev, check = assess(entry["found"], it)
        if year and not check:
            out[it.key] = year
    return out


def decide_found(found: dict[str, int], ri: Reissue | None = None) -> tuple[int | None, str | None]:
    """Earliest year from the most trusted tier of catalogue evidence (no item context).

    For a song the playlists hold as a remaster / reissue / anniversary or deluxe edition, a catalogue answer can be
    the reissue itself: a year at or after a remaster named in a title ("2011 Remaster") is dropped, and the earliest
    year any catalogue or store knows wins across tiers — the Cleanup tab moves copies into this year, so it must be
    the original's."""
    ev = _plausible([Evidence(y, s) for s, y in (found or {}).items() if y and TRUST.get(s, 0) >= 2])
    if ri and ri.strength:
        cut = min(ri.tag_years) if ri.tag_years else None
        ev = [e for e in ev if cut is None or e.year < cut]
        if not ev:
            return None, None
        best = min(ev, key=lambda e: (e.year, -e.trust))
        return best.year, best.source
    if not ev:
        return None, None
    top = max(e.trust for e in ev)
    best = _earliest_release(min((e for e in ev if e.trust == top), key=lambda e: e.year), ev)
    return best.year, best.source


# which catalogue a source is: two of them agreeing is corroboration, one asked twice is not
_FAMILY = {"musicbrainz": "mb", "musicbrainz-search": "mb", "musicbrainz-isrc": "mb", "discogs": "discogs", "deezer": "deezer", "itunes": "itunes"}
# facts about the recording itself (an identified MusicBrainz recording, its ISRC, a Discogs master), not a text search
_RECORDING_LEVEL = {"musicbrainz", "musicbrainz-isrc", "discogs"}


def year_strength(found: dict[str, int] | None, year: int | None) -> str:
    """How far a verified year can be trusted to move a song between year playlists unattended:

    strong  a recording-level catalogue fact (an identified MusicBrainz recording, its ISRC, a Discogs master) says
            this year, or two independent catalogues agree on it, or a store dates the single a year before the
            recording-level fact dates its album;
    weak    anything less (a MusicBrainz text search alone, one store alone): shown, and asked about, never acted on."""
    if not year:
        return ""
    got = {s: y for s, y in (found or {}).items() if y and s in _FAMILY}
    fams = {_FAMILY[s] for s, y in got.items() if y == year}
    if len(fams) >= 2 or any(s in _RECORDING_LEVEL and y == year for s, y in got.items()):
        return "strong"
    if any(s in _RECORDING_LEVEL and 0 < y - year <= EARLIER_RELEASE_YEARS for s, y in got.items()) and fams:
        return "strong"
    return "weak"


def verdict(entry: dict | None, ri: Reissue | None = None) -> dict:
    """The verified year of a cache entry with how far it can be trusted: {"year", "source", "strength", "current"}.
    `current` says the entry was matched under the present rules (MATCH_VERSION); only a current, strong verdict moves
    a song unattended."""
    if not entry or entry.get("v") != CACHE_VERSION:
        return {"year": None, "source": None, "strength": "", "current": False, "agree": 0}
    found = entry.get("found") or {}
    y, src = decide_found(found, ri)
    agree = len({_FAMILY[s] for s, v in found.items() if s in _FAMILY and v == y}) if y else 0
    return {"year": y, "source": src, "strength": year_strength(found, y), "current": entry.get("m") == MATCH_VERSION, "agree": agree}


def annotate_duplicate_years(dups: list[dict], cfg: dict, http, deadline: Deadline | None = None) -> int:
    """Attach the catalogue-verified year to duplicate reports so the wrong-year copy is obvious.

    Songs already verified for the feed come free from the cache (same key). Otherwise a bounded number of
    songs filed in more than one year are looked up per run; the rest follow on later runs."""
    rcfg = cfg.get("resolve") or {}
    budget = int(rcfg.get("max_duplicate_year_lookups_per_run", 120))
    deadline = deadline or Deadline(None)
    cache = _load_cache()
    today_s = date.today().isoformat()
    looked = 0
    # a song filed in more than one year is what a verified year settles: those are looked up first, the exact
    # same video in two years before two different uploads of it
    spans = lambda d: len(d.get("years") or []) > 1   # noqa: E731
    order = sorted(dups, key=lambda d: (0 if "cross-year" in (d.get("kinds") or [d.get("kind")]) else 1 if spans(d) else 2, -int(d["years"][0]) if d.get("years") else 0))
    for d in order:
        k = item_key(d["artist"], d["title"])          # same key the feed uses, so feed verifications come free
        entry = cache.get(k)
        # a copy that is a remaster / reissue / deluxe edition (its title or album says so): the original is looked
        # up under the base title through the whole chain, and an entry from before that is asked again
        ri = reissue_of([d.get("title")] + [x for e in d.get("entries") or [] for x in (e.get("title"), e.get("album"))])
        stale = entry is not None and ((bool(ri.strength) and not entry.get("reissue")) or entry.get("m") != MATCH_VERSION)
        if (entry is None or entry.get("v") != CACHE_VERSION or stale) and looked < budget and spans(d) and not deadline.expired:
            looked += 1
            entry = lookup_track(http, d["artist"], base_title(d["title"]) if ri.strength else d["title"], cfg, reissue=bool(ri.strength))
            cache[k] = entry
            if looked % FLUSH_EVERY == 0:
                _save_cache(cache, cfg)
        for f in ("verified_year", "verified_source", "verified_strength", "verified_current", "verified_link"):
            d.pop(f, None)
        if entry and entry.get("v") == CACHE_VERSION:
            entry["seen"] = today_s
            vd = verdict(entry, ri)
            if vd["year"]:
                d["verified_year"], d["verified_source"] = vd["year"], LABEL.get(vd["source"], vd["source"]) + (" · original of a reissue" if ri.strength else "")
                d["verified_strength"], d["verified_current"] = vd["strength"], vd["current"]
                if entry.get("discogs_url") and (entry.get("found") or {}).get("discogs"):
                    d["verified_link"] = entry["discogs_url"]   # "Data provided by Discogs" (its API terms)
        # each remix (live take…) of the song is dated as itself, from what is already known about it (free)
        own = {}
        for e in d.get("entries") or []:
            v = e.get("variation") or ""
            if ":" not in v and v not in ("remix", "live", "acoustic", "instrumental", "demo") or v in own:
                continue
            vd = verdict(cache.get(item_key(d["artist"], e.get("title") or "")))
            if vd["year"]:
                own[v] = {"year": vd["year"], "strength": vd["strength"], "current": vd["current"]}
        if own:
            d["variation_years"] = own
        else:
            d.pop("variation_years", None)
    _save_cache(cache, cfg)
    log.info("duplicate report: %d songs filed in more than one year verified this run", looked)
    return looked
