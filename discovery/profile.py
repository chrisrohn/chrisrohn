"""Build the taste profile for Chris Rohn's New Music.

Inputs (all free):
  * Last.fm  – user.getTopArtists for `tt_discotheque` over several periods, artist.getSimilar, artist.getTopTags,
               tag.getTopArtists for the strongest genre tags (the acts that define the genres you play)
  * ListenBrainz labs – similar-artists graph (by MusicBrainz artist id)
  * MusicBrainz – artist MBID lookup (cached forever in data/cache/artists.json)
  * Your public YouTube Music year playlists – artists you already saved (strong positive signal + de-dupe list)
  * Optional frozen Everynoise genre pages (`python -m discovery seed-everynoise`)

Output: data/profile.json
  {"artists": {norm_name: {"name", "affinity", "kind": "direct"|"saved"|"similar"|"genre", "mbid", "via"}},
   "tags": {tag: weight}, "saved": {item_key: {...}}, "youtube": {"years", "skipped", "channel", "entries", "checked_at"},
   "built_at": iso, "version": PROFILE_VERSION}

  kind "direct" = you play them (Last.fm / seeds); "saved" = only known from the year playlists (one save in 1987 is
  not the same signal as a scrobbled favourite); "similar" = inherited from a direct artist; "genre" = one of the
  top artists Last.fm lists under a genre tag you play (`via` names the tags).
"""
from __future__ import annotations

import math
import os
import re
from collections import defaultdict
from datetime import date
from typing import Any

from .history import StationHistory
from .util import CACHE_DIR, DATA_DIR, PROFILE_VERSION, Http, item_key, log, norm, read_json, read_versioned, utcnow, write_json, write_versioned

LASTFM_API = "https://ws.audioscrobbler.com/2.0/"
LB_LABS_SIMILAR = "https://labs.api.listenbrainz.org/similar-artists/json"
LB_SIMILAR_ALGORITHM = os.environ.get(
    "LB_SIMILAR_ALGORITHM",
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30",
)
MB_API = "https://musicbrainz.org/ws/2"

ARTIST_CACHE_PATH = CACHE_DIR / "artists.json"
ARTIST_CACHE_VERSION = 1   # bump when the keying (norm) or row shape changes: the file is then rebuilt, not misread
PROFILE_PATH = DATA_DIR / "profile.json"
# What the profile last learned from Last.fm while Last.fm was answering: every artist it knew through the charts, the
# similar-artist and genre lookups (affinity, kind, MusicBrainz id, via) and the tag table. A rebuild that Last.fm
# refuses is healed from it (heal_from_snapshot) instead of quietly losing all of that.
LASTFM_SNAPSHOT_FILE = "profile_lastfm.json"      # beside profile.json
LASTFM_SNAPSHOT_VERSION = 1
LASTFM_MAX_FAILED_SHARE = 0.2   # more of a rebuild's Last.fm calls refused than this: the rebuild does not count as a good one


# Last.fm's own error codes that mean "this key is refused", not "this one request failed": an invalid or suspended
# key, a failed authentication, a rate limit. They come with HTTP 403 (429 for the rate limit) and a JSON body.
LASTFM_REFUSALS = {4: "authentication failed", 10: "invalid API key", 26: "API key suspended", 29: "rate limit exceeded"}
LASTFM_TRIP = 5   # refusals in a row after which the rest of the run stops asking (869 doomed requests on 2026-12-02)


class LastFm:
    """Last.fm's web API, one JSON request a call. It keeps count of what it was refused: `down` trips after
    LASTFM_TRIP refusals in a row and every later call answers {} at once, `error` says why in Last.fm's own words,
    and `status()` is what the profile, ⚙ feed health and the site's notice report. From 2026-12-01 every call of
    every workflow came back 403 and nothing said so: the profile was rebuilt without its charts, tags and similar
    artists, and the new-act source returned nothing for days."""

    def __init__(self, http: Http, api_key: str | None):
        self.http = http
        self.key = api_key
        self.calls = 0          # requests that reached Last.fm (or its cache)
        self.failed = 0         # … that came back refused or broken
        self.refused = 0        # refusals in a row
        self.down = False       # tripped: no more requests this run
        self.error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    @property
    def available(self) -> bool:
        """A key is set and Last.fm has not refused it this run."""
        return bool(self.key) and not self.down

    def status(self) -> dict:
        """{"ok", "calls", "failed", "error"}: ok only when a key is set, something was asked and nothing tripped."""
        return {"ok": bool(self.key) and not self.down and (self.calls == 0 or self.failed < self.calls), "calls": self.calls, "failed": self.failed,
                "error": self.error if (self.down or self.failed) else (None if self.key else "LASTFM_API_KEY is not set")}

    def _refusal(self, method: str, why: str) -> None:
        self.failed += 1
        self.refused += 1
        self.error = why
        if self.refused >= LASTFM_TRIP and not self.down:
            self.down = True
            log.error("last.fm refuses the key (%s): %d refusals in a row, no more requests this run. Check the key at https://www.last.fm/api/accounts "
                      "and the LASTFM_API_KEY secret.", why, self.refused)
        else:
            log.warning("last.fm %s refused: %s", method, why)

    def call(self, method: str, *, cache: bool = True, **params: Any) -> dict:
        """One Last.fm request as JSON; {} on any failure (logged, never with the request URL: it carries the key).
        `cache=False` for pages that would only bloat the HTTP cache (the scrobble log)."""
        if not self.key or self.down:
            return {}
        params.update({"method": method, "api_key": self.key, "format": "json"})
        self.calls += 1
        try:
            data = self.http.get(LASTFM_API, params=params, cache=cache)
        except Exception as exc:  # noqa: BLE001
            resp = getattr(exc, "response", None)
            status = getattr(resp, "status_code", None)
            code, message = None, ""
            try:
                body = resp.json() if resp is not None else {}
                code, message = body.get("error"), str(body.get("message") or "")
            except Exception:  # noqa: BLE001
                pass
            if status in (401, 403, 429) or code in LASTFM_REFUSALS:
                label = LASTFM_REFUSALS.get(code) or message.split(" - ")[0] or "refused"
                self._refusal(method, f"HTTP {status}: {label}" + (f" (Last.fm error {code})" if code else ""))
            else:
                self.failed += 1
                self.error = f"HTTP {status}" if status else type(exc).__name__
                log.warning("last.fm %s failed: %s", method, self.error)
            return {}
        if isinstance(data, dict) and data.get("error"):
            if data.get("error") in LASTFM_REFUSALS:
                self._refusal(method, f"{LASTFM_REFUSALS[data['error']]} (Last.fm error {data['error']})")
            else:
                self.failed += 1
                log.warning("last.fm %s error: %s", method, data.get("message"))
            return {}
        self.refused = 0
        return data or {}

    def top_artists(self, user: str, period: str, limit: int = 0) -> list[dict]:
        """user.getTopArtists, most played first, 200 a request; `limit` <= 0 = every artist Last.fm has (as many
        pages as it reports), else the top `limit`."""
        out: list[dict] = []
        page = 1
        while limit <= 0 or len(out) < limit:
            per = 200 if limit <= 0 else min(200, limit - len(out))
            data = self.call("user.gettopartists", user=user, period=period, limit=per, page=page)
            arts = (data.get("topartists") or {}).get("artist") or []
            if not arts:
                break
            out.extend(arts)
            attrs = (data.get("topartists") or {}).get("@attr") or {}
            if page >= int(attrs.get("totalPages", 1) or 1):
                break
            page += 1
        return out[:limit] if limit > 0 else out

    def _paged(self, method: str, outer: str, inner: str, limit: int, *, cache: bool = True, **params: Any) -> list[dict]:
        """Every row of a paged list, 1000 a request; `limit` <= 0 = every page Last.fm reports."""
        out: list[dict] = []
        page = 1
        while limit <= 0 or len(out) < limit:
            per = 1000 if limit <= 0 else min(1000, limit - len(out))
            data = self.call(method, cache=cache, limit=per, page=page, **params)
            rows = (data.get(outer) or {}).get(inner) or []
            if not rows:
                break
            out.extend(rows)
            attrs = (data.get(outer) or {}).get("@attr") or {}
            if page >= int(attrs.get("totalPages", 1) or 1):
                break
            page += 1
        return out[:limit] if limit > 0 else out

    def top_tracks(self, user: str, limit: int = 0, period: str = "overall") -> list[dict]:
        """The tracks this user has played, most played first, with play counts; `limit` <= 0 = every track ever
        scrobbled (the catalog: user.getTopTracks over `overall` is the whole play history, one row a track)."""
        return self._paged("user.gettoptracks", "toptracks", "track", limit, cache=limit > 0, user=user, period=period)

    def loved_tracks(self, user: str, limit: int = 0) -> list[dict]:
        return self._paged("user.getlovedtracks", "lovedtracks", "track", limit, cache=limit > 0, user=user)

    def recent_tracks(self, user: str, *, from_uts: int | None = None, to_uts: int | None = None, page: int = 1, limit: int = 200) -> tuple[list[dict], dict]:
        """One page of the scrobble log (user.getRecentTracks, newest first, 200 a page at most), between the two
        Unix times when given, with the page's "@attr" (total, totalPages). Never cached: the log is walked once.
        A "now playing" row carries no date and is left out."""
        extra: dict[str, Any] = {}
        if from_uts is not None:
            extra["from"] = int(from_uts)
        if to_uts is not None:
            extra["to"] = int(to_uts)
        data = self.call("user.getrecenttracks", cache=False, user=user, limit=min(200, max(1, int(limit))), page=max(1, int(page)), **extra)
        rt = data.get("recenttracks") or {}
        rows = [t for t in (rt.get("track") or []) if isinstance(t, dict) and (t.get("date") or {}).get("uts")]
        return rows, dict(rt.get("@attr") or {})

    def artist_top_tracks(self, artist: str, limit: int) -> list[dict]:
        data = self.call("artist.gettoptracks", artist=artist, limit=limit, autocorrect=1)
        return (data.get("toptracks") or {}).get("track") or []

    def similar(self, artist: str, limit: int) -> list[dict]:
        data = self.call("artist.getsimilar", artist=artist, limit=limit, autocorrect=1)
        return (data.get("similarartists") or {}).get("artist") or []

    def top_tags(self, artist: str) -> list[dict]:
        data = self.call("artist.gettoptags", artist=artist, autocorrect=1)
        return (data.get("toptags") or {}).get("tag") or []

    def tag_top_artists(self, tag: str, limit: int) -> list[dict]:
        """The artists Last.fm ranks highest under a tag (tag.getTopArtists, 100 a page), best first."""
        return self._paged("tag.gettopartists", "topartists", "artist", limit, tag=tag)


# Last.fm tags that describe where an act is from or who sings, not what it sounds like: they never seed genre artists
NOT_A_GENRE = {"french", "german", "canadian", "australian", "british", "american", "swedish", "norwegian", "danish", "japanese", "uk", "usa", "brazilian",
               "italian", "belgian", "dutch", "irish", "scottish", "finnish", "spanish", "female vocalists", "male vocalists", "female vocalist", "male vocalist",
               "seen live", "favorites", "favourites", "love", "awesome", "beautiful", "cool", "under 2000 listeners", "all", "albums i own", "singer songwriter"}


def genre_tags(tags: dict[str, float], n: int) -> list[tuple[str, float]]:
    """The strongest genre tags of the table: positive weight, not a nationality or a descriptor, best first."""
    ranked = sorted(((t, w) for t, w in tags.items() if w > 0 and t and t not in NOT_A_GENRE), key=lambda tw: -tw[1])
    return ranked[:max(0, int(n))]


def genre_artists(lastfm: LastFm, tags: dict[str, float], pcfg: dict, exclude: set[str]) -> dict[str, dict]:
    """Kind "genre": Last.fm's top artists under the profile's strongest genre tags, weighted by the tag and their
    rank under it; an act under several tags keeps the best weight and every tag in `via`. Names in `exclude`
    (the direct and similar artists) are left to those kinds."""
    n_tags = int(pcfg.get("genre_top_tags", 0) or 0)
    per = int(pcfg.get("genre_artists_per_tag", 0) or 0)
    weight = float(pcfg.get("genre_weight", 0.25) or 0)
    out: dict[str, dict] = {}
    if not lastfm.enabled or n_tags <= 0 or per <= 0 or weight <= 0:
        return out
    for tag, tw in genre_tags(tags, n_tags):
        arts = lastfm.tag_top_artists(tag, per)
        for i, a in enumerate(arts):
            name = a.get("name") or ""
            n = norm(name)
            if not n or n in exclude:
                continue
            aff = round(weight * float(tw) * (1.0 / math.log2(i + 2)), 4)
            entry = out.setdefault(n, {"name": name, "affinity": 0.0, "kind": "genre", "mbid": a.get("mbid") or None, "via": []})
            entry["affinity"] = max(entry["affinity"], aff)
            entry["mbid"] = entry["mbid"] or a.get("mbid") or None
            if tag not in entry["via"]:
                entry["via"].append(tag)
        log.info("last.fm genre %s: %d artists", tag, len(arts))
    return out


def ranked_artists(profile: dict, kinds: list[str] | tuple[str, ...] | None = None, limit: int | None = None, *, with_mbid: bool = False) -> list[dict]:
    """The profile's artists of the given kinds (default: the acts you play), strongest affinity first — the pool the
    artist-watch sources rotate through. `with_mbid` keeps only artists with a MusicBrainz id."""
    wanted = set(kinds or ("direct",))
    rows = [e for e in (profile.get("artists") or {}).values() if e.get("kind") in wanted and (not with_mbid or e.get("mbid"))]
    rows.sort(key=lambda e: (-float(e.get("affinity") or 0), norm(e.get("name"))))
    return rows[:limit] if limit else rows


class ArtistIds:
    """Persistent name -> MusicBrainz id map (MB search is 1 req/s, so cache for good)."""

    def __init__(self, http: Http):
        self.http = http
        self.cache: dict[str, Any] = read_versioned(ARTIST_CACHE_PATH, ARTIST_CACHE_VERSION, {})
        self.dirty = False

    def mbid(self, name: str, hint: str | None = None) -> str | None:
        n = norm(name)
        if not n:
            return None
        if hint and re.fullmatch(r"[0-9a-f-]{36}", hint):
            if self.cache.get(n) != hint:
                self.cache[n] = hint
                self.dirty = True
            return hint
        if n in self.cache:
            return self.cache[n] or None
        try:
            data = self.http.get(f"{MB_API}/artist/", params={"query": f'artist:"{name}"', "fmt": "json", "limit": 3})
        except Exception as exc:  # noqa: BLE001
            log.debug("MB artist lookup failed for %s: %s", name, exc)
            return None
        best = None
        for a in data.get("artists") or []:
            if norm(a.get("name")) == n or int(a.get("score", 0)) >= 95:
                best = a
                break
        self.cache[n] = best.get("id") if best else None
        self.dirty = True
        return self.cache[n]

    def save(self) -> None:
        if self.dirty:
            write_versioned(ARTIST_CACHE_PATH, ARTIST_CACHE_VERSION, self.cache)
            self.dirty = False


def listenbrainz_similar(http: Http, mbid: str, limit: int) -> list[dict]:
    try:
        data = http.get(LB_LABS_SIMILAR, params={"artist_mbids": mbid, "algorithm": LB_SIMILAR_ALGORITHM})
    except Exception as exc:  # noqa: BLE001
        log.debug("LB similar failed for %s: %s", mbid, exc)
        return []
    rows = data if isinstance(data, list) else []
    rows = [r for r in rows if r.get("artist_mbid") and r.get("artist_mbid") != mbid]
    rows.sort(key=lambda r: -float(r.get("score", 0)))
    return rows[:limit]


def _loose_year_match(title: str, pattern: str):
    """Tolerant match: the pattern's words (any order/case/punctuation) plus a 4-digit year somewhere in the title."""
    words = norm(pattern.replace("{year}", " "))
    t = norm(title)
    if words and words in t:
        m = re.search(r"\b(19[5-9]\d|20\d\d)\b", t)
        if m:
            class _M:  # mimic re.Match.group(1)
                def __init__(self, y): self._y = y
                def group(self, i): return self._y
            return _M(m.group(1))
    return None


def discover_playlists(cfg: dict, yt) -> tuple[dict[str, str], str | None, str | None]:
    """Find every '<year> | Indie Discotheque' library playlist (+ the Skipped playlist) on your channel.

    Uses one configured playlist to learn the channel id, then lists the channel's public playlists.
    Returns ({year: playlistId}, skipped_playlist_id, channel_id).
    """
    ycfg = cfg.get("youtube_music") or {}
    pattern = ycfg.get("playlist_title_pattern", "{year} | Indie Discotheque")
    rx = re.compile("^" + re.escape(pattern).replace(re.escape("{year}"), r"(\d{4})") + "$", re.I)
    found: dict[str, str] = {str(y): pid for y, pid in (ycfg.get("playlists") or {}).items()}
    skipped = ycfg.get("skipped_playlist_id") or None
    skipped_title = (ycfg.get("skipped_playlist_title") or "").strip().lower()
    channel = ycfg.get("channel_id") or None
    for pid in list(found.values()):
        if channel:
            break
        try:
            pl = yt.get_playlist(pid, limit=1)
            author = pl.get("author")
            if isinstance(author, list):
                author = author[0] if author else {}
            channel = (author or {}).get("id") or (author or {}).get("browseId")
            if channel and not str(channel).startswith("UC"):
                channel = None
        except Exception as exc:  # noqa: BLE001
            log.warning("playlist %s lookup failed while finding your channel: %s", pid, exc)
    if not channel:
        log.warning("could not determine the YouTube channel that owns the year playlists; set youtube_music.channel_id in config.yaml (the UC… id of your channel)")
    if channel:
        try:
            user = yt.get_user(channel)
            params = ((user.get("playlists") or {}).get("params"))
            pls = yt.get_user_playlists(channel, params) if params else []
            log.info("channel %s: %d public playlists listed", channel, len(pls))
            for pl in pls:
                title = (pl.get("title") or "").strip()
                m = rx.match(title) or _loose_year_match(title, pattern)
                if m and pl.get("playlistId"):
                    found.setdefault(m.group(1), pl["playlistId"])
                elif skipped_title and title.lower() == skipped_title and pl.get("playlistId"):
                    skipped = skipped or pl["playlistId"]
        except Exception as exc:  # noqa: BLE001
            log.warning("could not list channel playlists (%s); using configured IDs only", exc)
    return found, skipped, channel


KIND_ORDER = ("same-video", "cross-year", "same-song", "versions")


def find_duplicates(where: dict[str, list[dict]] | list[dict]) -> list[dict]:
    """Every song the year playlists hold more than once, one report item per song, with every copy listed.

    A song is an artist plus a title with its edition suffixes peeled off (discovery/editions.py), so the audio
    track, the official video, a remaster and a radio edit of the same song land in one item. Each item names the
    problems it has, from the most mechanical to the most judgement-bound:

        same-video   the exact same video twice in one year playlist (an extra copy: remove it, one stays)
        cross-year   the same edition filed in two different years (a filing question: the verified year decides)
        same-song    two different uploads of the same edition (audio and video, two channels: pick one to keep)
        versions     two editions of the song (original and remix, radio and extended: a judgement call)

    Accepts either {video id: [entry, ...]} or the flat `youtube.entries` list stored in profile.json, so the daily
    build can recompute the report from the stored playlist scan instead of trusting a days-old profile."""
    from .editions import edition_of, song_key

    rows = [{**e, "videoId": e.get("videoId") or vid} for vid, es in where.items() for e in es] if isinstance(where, dict) else list(where)
    songs: dict[tuple[str, str], list[dict]] = {}
    for e in rows:
        if e.get("videoId"):
            songs.setdefault(song_key(e.get("artist"), e.get("title")), []).append(e)
    out: list[dict] = []
    for entries in songs.values():
        if len(entries) < 2:
            continue
        shaped = []
        for e in entries:
            ed = edition_of(e.get("title"))
            row = {"year": str(e.get("year") or ""), "playlistId": e.get("playlistId"), "videoId": e["videoId"], "position": e.get("position"),
                   "title": e.get("title") or "", "edition": ed["edition"], "label": ed["label"], "variation": ed["variant"]}
            for k in ("album", "duration", "videoType"):
                if e.get(k) is not None:
                    row[k] = e[k]
            if e.get("avail") is False:
                row["avail"] = False
            shaped.append(row)
        kinds = kinds_of(shaped)
        if not kinds:
            continue
        shaped.sort(key=lambda r: (r["year"], r["position"] if isinstance(r["position"], int) else 0), reverse=True)
        # the item's own title is the plainest one on file (the original where there is one)
        first = min(entries, key=lambda e: (edition_of(e.get("title"))["edition"] != "original", len(e.get("title") or "")))
        core = edition_of(first.get("title"))["core"]
        years = sorted({r["year"] for r in shaped}, reverse=True)
        out.append({"key": item_key(first.get("artist") or "", core), "artist": first.get("artist") or "", "title": core,
                    "kind": kinds[0], "kinds": kinds, "years": years, "count": len(shaped), "uploads": len({r["videoId"] for r in shaped}),
                    "editions": sorted({r["edition"] for r in shaped}), "entries": shaped})
    out.sort(key=lambda d: (d["years"][0], d["artist"].lower(), d["title"].lower()), reverse=True)
    return out


def playlist_items(tracks: list[dict], year: str = "") -> list[dict]:
    """The rows of a playlist reading, each playlist item once. YouTube Music's continuations can hand a large
    playlist's row back twice; the repeat carries the same setVideoId (the item's own id), whereas a song really
    added twice has two. Counting the repeats as copies filled the Cleanup tab with extra copies YouTube does not hold."""
    seen: set[str] = set()
    out: list[dict] = []
    for t in tracks:
        sid = t.get("setVideoId")
        if sid and sid in seen:
            continue
        if sid:
            seen.add(sid)
        out.append(t)
    if len(out) < len(tracks):
        log.warning("playlist %s: %d repeated rows in the reading dropped (same playlist item read twice)", year, len(tracks) - len(out))
    return out


def kinds_of(entries: list[dict]) -> list[str]:
    """The problems a song's rows add up to, in KIND_ORDER (see find_duplicates). The site recomputes this as rows
    are cleaned, with the same rules in site/src/editions.js.

    Rows are compared per variation (editions.py variation_of), not per edition: two different remixes of a song are
    two variations to keep, never "two uploads of the same edition" to cut to one (2026-11-28: 277 songs had a
    remix listed for removal that way)."""
    per_playlist: dict[tuple[str, str], int] = {}
    years_by_edition: dict[str, set[str]] = {}
    videos_by_edition: dict[str, set[str]] = {}
    for r in entries:
        per_playlist[(r.get("playlistId") or r.get("year") or "", r["videoId"])] = per_playlist.get((r.get("playlistId") or r.get("year") or "", r["videoId"]), 0) + 1
        v = r.get("variation") or r.get("edition") or "original"
        years_by_edition.setdefault(v, set()).add(str(r.get("year") or ""))
        videos_by_edition.setdefault(v, set()).add(r["videoId"])
    kinds = []
    if any(n > 1 for n in per_playlist.values()):
        kinds.append("same-video")
    if any(len(ys) > 1 for ys in years_by_edition.values()):
        kinds.append("cross-year")
    if any(len(vs) > 1 for vs in videos_by_edition.values()):
        kinds.append("same-song")
    if len(videos_by_edition) > 1:
        kinds.append("versions")
    return kinds


def youtube_playlist_seeds(cfg: dict) -> tuple[dict[str, float], dict[str, dict], list[dict], dict]:
    """Read your public year playlists (no auth) → artist counts, saved/skipped keys, recent picks, playlist map."""
    artists: dict[str, float] = defaultdict(float)
    saved: dict[str, dict] = {}
    picks: list[dict] = []
    meta: dict = {"years": {}, "skipped": None, "channel": None, "entries": [], "checked_at": None}
    try:
        from .resolve import ytmusic
        yt = ytmusic(cfg)
    except ImportError:
        return artists, saved, picks, meta
    years, skipped, channel = discover_playlists(cfg, yt)
    meta.update({"years": years, "skipped": skipped, "channel": channel})
    picks_n = int((cfg.get("youtube_music") or {}).get("picks_count", 40))
    current = str(date.today().year)
    where: dict[str, list[dict]] = {}   # video id → every playlist entry it appears in (across all years)
    for year, pid in sorted(years.items(), reverse=True):
        try:
            pl = yt.get_playlist(pid, limit=None)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read playlist %s (%s): %s", year, pid, exc)
            continue
        tracks = playlist_items(pl.get("tracks") or [], year)
        weight = 1.0 + 0.25 * max(0, int(year) - 2023) if str(year).isdigit() else 1.0
        for pos, t in enumerate(tracks):
            title = t.get("title") or ""
            names = [a.get("name") for a in (t.get("artists") or []) if a.get("name")]
            for nme in names:
                artists[nme] += weight
            if names:
                k = item_key(names[0], title)
                saved[k] = {"artist": names[0], "title": title, "year": year, "videoId": t.get("videoId"), "decision": "up"}
                if t.get("videoId"):
                    # isAvailable is False for a row YouTube Music greys out in this region: the Cleanup tab swaps those
                    # what the Cleanup tab compares copies by: the album, the length and whether it is the audio track or a video
                    album = (t.get("album") or {}).get("name") if isinstance(t.get("album"), dict) else None
                    where.setdefault(t["videoId"], []).append({"year": year, "playlistId": pid, "position": pos, "videoId": t["videoId"], "artist": names[0], "title": title,
                                                               "avail": bool(t.get("isAvailable", True)), "album": album, "duration": t.get("duration_seconds"), "videoType": t.get("videoType")})
        if year == current:
            for t in tracks[-picks_n:][::-1]:
                names = [a.get("name") for a in (t.get("artists") or []) if a.get("name")]
                thumbs = t.get("thumbnails") or []
                picks.append({"artist": names[0] if names else "", "title": t.get("title") or "", "videoId": t.get("videoId"),
                              "year": year, "thumbnail": thumbs[-1]["url"] if thumbs else None, "album": (t.get("album") or {}).get("name")})
        log.info("playlist %s: %d tracks (%d not available here)", year, len(tracks), sum(1 for t in tracks if t.get("isAvailable") is False))
    # the raw scan is what the build derives the duplicate report from (so a logic change never waits for a rebuild)
    meta["entries"] = [e for entries in where.values() for e in entries]
    meta["checked_at"] = utcnow().isoformat()
    dups = find_duplicates(where)
    if dups:
        log.warning("%d duplicated songs across the year playlists", len(dups))
    if skipped:
        try:
            pl = yt.get_playlist(skipped, limit=None)
            for t in pl.get("tracks") or []:
                names = [a.get("name") for a in (t.get("artists") or []) if a.get("name")]
                if names:
                    saved[item_key(names[0], t.get("title") or "")] = {"artist": names[0], "title": t.get("title"), "videoId": t.get("videoId"), "decision": "down"}
            log.info("skipped playlist: %d tracks", len(pl.get("tracks") or []))
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read skipped playlist %s: %s", skipped, exc)
    return artists, saved, picks, meta


def build_profile(cfg: dict, http: Http) -> dict:
    pcfg = cfg["profile"]
    lastfm = LastFm(http, os.environ.get("LASTFM_API_KEY"))
    ids = ArtistIds(http)
    user = cfg["station"]["lastfm_user"]

    direct: dict[str, dict] = {}

    def add_direct(name: str, weight: float, via: str, mbid: str | None = None) -> None:
        n = norm(name)
        if not n:
            return
        entry = direct.setdefault(n, {"name": name, "affinity": 0.0, "kind": "direct", "mbid": mbid, "via": []})
        entry["affinity"] += weight
        entry["mbid"] = entry["mbid"] or mbid
        if via not in entry["via"]:
            entry["via"].append(via)

    # 1. Last.fm top artists across periods (rank-decayed weight)
    charts = 0     # period charts Last.fm answered: none with a key set means it is refusing, and the snapshot stands in below
    if lastfm.enabled:
        for period, pw in (pcfg.get("lastfm_periods") or {}).items():
            arts = lastfm.top_artists(user, period, int(pcfg.get("lastfm_top_artists_limit", 300)))
            charts += bool(arts)
            log.info("last.fm %s: %d artists", period, len(arts))
            for i, a in enumerate(arts):
                w = pw * (1.0 / math.log2(i + 2))
                add_direct(a["name"], w, f"lastfm:{period}", a.get("mbid") or None)
    else:
        log.warning("LASTFM_API_KEY not set — profile will rely on playlists + seeds only")

    # 1b. The station's whole play history (data/catalog_history.json, every track since the first scrobble): every
    #     act played at least `history_min_plays` times is one you play, weighted by its all-time plays — so the
    #     profile, and the artist watches that read it, cover the whole of Indie Discotheque and not only the top
    #     `lastfm_top_artists_limit` of each period
    history = StationHistory.load(reference=int(pcfg.get("history_reference_plays", 500)))
    hist_w = float(pcfg.get("history_weight", 0.0) or 0.0)
    if history and hist_w:
        tops = history.top_artists(int(pcfg.get("history_min_plays", 20)))
        most = math.log10((tops[0][1] if tops else 1) + 1)
        for name, plays in tops:
            add_direct(name, hist_w * math.log10(plays + 1) / most, "lastfm:history")
        log.info("last.fm history: %d acts played %d+ times", len(tops), int(pcfg.get("history_min_plays", 20)))

    # 2. Your YouTube Music year playlists. Artists Last.fm never saw are kept apart as kind "saved": a library
    #    entry is a real signal, but not "you play them".
    yt_artists, saved, picks, yt_meta = youtube_playlist_seeds(cfg)
    for name, cnt in yt_artists.items():
        add_direct(name, 0.6 * math.log2(cnt + 1), "ytmusic-playlists")

    # 3. Manual + Everynoise seeds
    for name in pcfg.get("seed_artists") or []:
        add_direct(name, 1.0, "seed")
    for slug, names in (read_json(DATA_DIR / "seeds_everynoise.json", {}) or {}).items():
        for i, name in enumerate(names[:150]):
            add_direct(name, 0.5 / math.log2(i + 2), f"everynoise:{slug}")

    if not direct:
        raise SystemExit("Empty profile: set LASTFM_API_KEY or add seed artists in config.yaml")

    # normalise direct affinities to [0, 1]
    top = max(e["affinity"] for e in direct.values())
    for e in direct.values():
        e["affinity"] = round(e["affinity"] / top, 4)
        if e["via"] == ["ytmusic-playlists"]:
            e["kind"] = "saved"

    # 4. Tags from Last.fm top tags of the top artists
    tags: dict[str, float] = defaultdict(float)
    ranked = sorted((e for e in direct.values() if e["kind"] == "direct"), key=lambda e: -e["affinity"]) or sorted(direct.values(), key=lambda e: -e["affinity"])
    expand_n = int(pcfg.get("expand_top_n", 100))
    tags_n = int(pcfg.get("tags_top_n", expand_n))
    if lastfm.enabled:
        for e in ranked[:max(expand_n, tags_n)]:
            for t in lastfm.top_tags(e["name"])[:8]:
                try:
                    cnt = int(t.get("count", 0))
                except (TypeError, ValueError):
                    cnt = 0
                if cnt < 10:
                    continue
                tags[norm(t["name"])] += e["affinity"] * cnt / 100.0
    for t, b in (pcfg.get("tag_boosts") or {}).items():
        tags[norm(t)] = tags.get(norm(t), 0.3) * float(b) + 0.2 * float(b)
    if tags:
        mx = max(tags.values())
        floor = float(pcfg.get("tag_floor", 0.02))
        tags = {t: round(v / mx, 4) for t, v in tags.items() if v / mx >= floor}
    for t, p in (pcfg.get("tag_penalties") or {}).items():
        tags[norm(t)] = float(p)

    # 5. Similar artists (Last.fm + ListenBrainz) inherit a fraction of affinity
    similar: dict[str, dict] = {}
    sim_w = float(pcfg.get("similar_weight", 0.35))
    per = int(pcfg.get("similar_per_artist", 10))
    for e in ranked[:expand_n]:
        found: list[tuple[str, float, str | None]] = []
        if lastfm.enabled:
            for s in lastfm.similar(e["name"], per):
                found.append((s["name"], float(s.get("match", 0.5)), s.get("mbid") or None))
        mbid = ids.mbid(e["name"], e.get("mbid"))
        e["mbid"] = mbid
        if mbid:
            for s in listenbrainz_similar(http, mbid, per):
                found.append((s.get("name") or "", min(1.0, float(s.get("score", 0)) / 100.0 + 0.3), s.get("artist_mbid")))
        for name, match, smbid in found:
            n = norm(name)
            if not n or n in direct:
                continue
            entry = similar.setdefault(n, {"name": name, "affinity": 0.0, "kind": "similar", "mbid": smbid, "via": []})
            entry["affinity"] = max(entry["affinity"], round(sim_w * e["affinity"] * match, 4))
            entry["mbid"] = entry["mbid"] or smbid
            if e["name"] not in entry["via"]:
                entry["via"].append(e["name"])
    ids.save()

    # 6. Genre artists: the acts Last.fm ranks highest under the genres you play (the scene, beyond the acts you know)
    genre = genre_artists(lastfm, tags, pcfg, set(direct) | set(similar))

    artists = {**genre, **similar, **direct}
    built_at = utcnow().isoformat()
    # Did Last.fm answer? A good rebuild refreshes the snapshot of its side; one it refused (no chart, the breaker
    # tripped, or too many calls failed) is healed from the snapshot, so an outage freezes that side of the taste
    # profile where it stood instead of deleting it. The playlists, the play history and the seeds are live either way.
    status = lastfm.status()
    good = lastfm.enabled and charts > 0 and not lastfm.down and status["failed"] <= LASTFM_MAX_FAILED_SHARE * max(1, status["calls"])
    prev = (read_json(PROFILE_PATH, None) or {}).get("lastfm") or {}
    if good:
        write_lastfm_snapshot(artists, tags, built_at)
        lastfm_state = {"ok": True, "calls": status["calls"], "failed": status["failed"]}
    else:
        snap = read_lastfm_snapshot()
        if snap:
            artists, tags = heal_from_snapshot(artists, tags, snap, pcfg)
        why = status["error"] or ("no chart came back" if lastfm.enabled else "LASTFM_API_KEY is not set")
        lastfm_state = {"ok": False, "calls": status["calls"], "failed": status["failed"], "error": why,
                        "since": prev.get("since") if prev.get("ok") is False and prev.get("since") else built_at[:10],
                        "snapshot": (snap or {}).get("built_at")}
        log.error("profile: Last.fm did not answer (%s). %s", why, f"Its side of the profile is carried forward from {snap.get('built_at', '?')[:10]}." if snap
                  else "No earlier snapshot of its side exists: this profile has no charts, learned tags or similar artists.")
    mb_index = {e["mbid"]: n for n, e in artists.items() if e.get("mbid")}
    kinds: dict[str, int] = defaultdict(int)
    for e in artists.values():
        kinds[e["kind"]] += 1
    profile = {
        "built_at": built_at,
        "version": PROFILE_VERSION,
        "lastfm_user": user,
        "counts": {"direct": kinds["direct"], "library": kinds["saved"], "similar": kinds["similar"], "genre": kinds["genre"], "tags": len(tags), "saved": len(saved)},
        "lastfm": lastfm_state,
        "artists": artists,
        "mbid_index": mb_index,
        "tags": tags,
        "saved": saved,
        "picks": picks,
        "youtube": yt_meta,
    }
    write_json(PROFILE_PATH, profile, compact=True)
    log.info("profile: %s", profile["counts"])
    return profile


LASTFM_KINDS = ("direct", "similar", "genre")   # the kinds Last.fm has a hand in; "saved" comes from the playlists alone


def write_lastfm_snapshot(artists: dict[str, dict], tags: dict[str, float], built_at: str) -> None:
    """Remember Last.fm's side of a good profile: the artists of the kinds it shapes, and the tag table."""
    rows = {n: [e.get("name"), e.get("affinity"), e.get("kind"), e.get("mbid"), e.get("via") or []] for n, e in artists.items() if e.get("kind") in LASTFM_KINDS}
    write_versioned(PROFILE_PATH.parent / LASTFM_SNAPSHOT_FILE, LASTFM_SNAPSHOT_VERSION, {"built_at": built_at, "artists": rows, "tags": dict(tags)})


def read_lastfm_snapshot() -> dict | None:
    snap = read_versioned(PROFILE_PATH.parent / LASTFM_SNAPSHOT_FILE, LASTFM_SNAPSHOT_VERSION, None)
    return snap if isinstance(snap, dict) and snap.get("artists") else None


def heal_from_snapshot(artists: dict[str, dict], tags: dict[str, float], snap: dict, pcfg: dict) -> tuple[dict[str, dict], dict[str, float]]:
    """A profile built while Last.fm refused, with Last.fm's side restored from the last good build.

    An artist the snapshot knows keeps the standing it had there: its affinity (the charts were part of it), its
    `via` (the Concerts tab reads the 12-month chart off it) and its MusicBrainz id (the MusicBrainz artist watch
    only asks artists that have one; 3,227 had on 2026-11-28, 601 after the refused rebuild of 12-02). The similar
    and genre artists come back unless today's build knows them better. Everything today's build found by itself —
    a new act in the playlists or the play history — stays as built. The tag table is the snapshot's, with the
    config's penalties as they are now."""
    out = dict(artists)
    for n, row in (snap.get("artists") or {}).items():
        try:
            name, affinity, kind, mbid, via = row
        except (TypeError, ValueError):
            continue
        cur = out.get(n)
        if cur is None:
            out[n] = {"name": name, "affinity": affinity, "kind": kind, "mbid": mbid, "via": list(via or [])}
            continue
        if kind == "direct":
            # known to both: the snapshot's affinity had the charts in it; today's sources are added to its `via`
            merged_via = list(via or []) + [v for v in (cur.get("via") or []) if v not in (via or [])]
            out[n] = {**cur, "affinity": affinity, "kind": "direct", "mbid": cur.get("mbid") or mbid, "via": merged_via}
        elif not cur.get("mbid") and mbid:
            out[n] = {**cur, "mbid": mbid}
    healed = dict(snap.get("tags") or {}) or dict(tags)
    for t, p in (pcfg.get("tag_penalties") or {}).items():
        healed[norm(t)] = float(p)
    return out, healed


def load_profile() -> dict:
    p = read_json(PROFILE_PATH, None)
    if not p:
        raise SystemExit("No profile yet — run `python -m discovery profile` first")
    return p


def scrape_everynoise(cfg: dict, http: Http) -> dict[str, list[str]]:
    """Everynoise is frozen but its genre pages are static HTML; harvest artist names as seeds."""
    out: dict[str, list[str]] = {}
    for slug in cfg["profile"].get("everynoise_genres") or []:
        url = f"https://everynoise.com/engenremap-{slug}.html"
        try:
            html = http.get(url, as_json=False, cache=False)
        except Exception as exc:  # noqa: BLE001
            log.warning("everynoise %s: %s", slug, exc)
            continue
        names = re.findall(r'class="genre scanme"[^>]*>([^<]+?)<', html)
        names = [re.sub(r"[»›]\s*$", "", n).strip() for n in names]
        names = [n for n in names if n and len(n) < 60]
        if names:
            out[slug] = names
            log.info("everynoise %s: %d artists", slug, len(names))
    write_json(DATA_DIR / "seeds_everynoise.json", out)
    return out
