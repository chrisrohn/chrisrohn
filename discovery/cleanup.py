"""The nightly clean-up of the year playlists: one copy of every take of every song, playable here, in its year.

Until 2026-11-28 the Cleanup tab's fixes ran only in a browser tab (the YouTube sign-in lived there), on a report up to
a day old, and only for songs held more than once. This job does the same work unattended, every night, from the
playlists as they are at that moment, and checks every copy with YouTube before it touches any:

 1. Read every year playlist through the YouTube Data API (1 unit per 50 rows) and ask videos.list about every video
    in them (1 unit per 50): deleted, private, rejected, blocked in the region, not embeddable, age-restricted (none
    of which plays in the site's player), its length, its channel (an "- Topic" channel is the audio track).
 2. Group the rows into songs (editions.song_key: the first credited act and the core title) and each song into its
    takes (editions.variation_of): an unremixed song is ONE take whatever its length — the regular version stays,
    the extended mix only when there is no regular one, the radio edit only when it is all there is; each remix
    (Fred Falke's, Villa's…), live take or acoustic version is a take of its own, kept once, its own length rule too.
 3. Pick the copy of each take that stays, by a fixed order, and say why: it plays here and on the site; it is the
    regular length; it is the audio track; it is the original issue, not a remaster or deluxe reissue; it is an
    official upload; it is song-length (not a preview); it already sits in the right year; it was filed first.
 4. Make it the right copy: a take with no playable copy gets a replacement (YouTube Music's counterpart, else one
    Data API search), a video gets its audio track (the pair YouTube Music names, else a song search) — every
    candidate checked with videos.list to play here and embed, to be the same take (editions.same_recording) and,
    for a replacement, to be within a few seconds of the dead copy's length.
 5. File it in its year, as the judge finds it (evidence.py): every catalogue, the ISRC, the label's own date, the day
    the station first played it and the year the curator filed it in, weighed together. The original by the song's
    earliest release, a remix or live take by its own. Anything released before the earliest year playlist
    (`youtube_music.first_year`, 1979) files into that one: 1975 → 1979. A year two witnesses name and none contradicts
    moves a copy; on a doubt it stays where it is and is looked up again on a later night. A move an earlier night made
    is judged again like any other, from the year the curator had filed it in.
 6. Undo what the job got wrong: a replacement by another act (until 2027-01-02 any "- Topic" upload of the same title
    would do) is taken out and the curator's own row put back.
 7. Write: the kept copy is added first, then the other copies are removed — each removal by the playlist item id read
    tonight, so a copy is never removed twice or by guesswork. Every write goes to data/cleanup_log.json with its
    reasons (the site can undo a removal from it). Before anything is removed the copy that stays is looked up once
    more, and afterwards the touched playlists are read again: an addition that did not take is made again.

Nothing waits for the curator. What the job is not sure of stays as it is, is listed with the reason, and is tried again.

Curator decisions travel with the ratings file (data/ratings.json → `cleanup.holds`, pushed by the site): a song marked
"looks fine" keeps its copies, a "right year" mark keeps it where it is, a row kept as the video stays the video. A copy the curator put back after the job had removed it is theirs: it is left.

Without the three secrets (YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN, see SETUP.md) nothing is written: the
job plans from the build's scan and publishes the plan, so the Cleanup tab shows what a night would do.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any
from zoneinfo import ZoneInfo

import requests

from . import evidence
from . import years as Y
from .editions import FORM_RANK, edition_of, same_recording, song_key
from .release_dates import first_played
from .util import CACHE_DIR, DATA_DIR, FIRST_YEAR, SITE_DATA_DIR, Deadline, Http, filing_year, first_year, item_key, log, norm, read_json, split_artists, utcnow, write_json

STATE_PATH = DATA_DIR / "cleanup_state.json"
LEDGER_PATH = DATA_DIR / "cleanup_log.json"
REPORT_PATH = SITE_DATA_DIR / "cleanup.json"
PROFILE_PATH = DATA_DIR / "profile.json"
RATINGS_PATH = DATA_DIR / "ratings.json"
REOPENED_PATH = DATA_DIR / "cleanup_reopened.json"
COUNTERPARTS = CACHE_DIR / "counterparts.json"
ATV = "MUSIC_VIDEO_TYPE_ATV"
OFFICIAL_TYPES = {ATV, "MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC"}
PT = ZoneInfo("America/Los_Angeles")   # the YouTube quota day

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "units_per_run": 40000,          # the night's ceiling of Data API units (the project has youtube_music.daily_quota a day)
    "lookup_every_copy": True,       # videos.list on every row every night: nothing is kept or removed on stale facts
    "move_to_verified_year": True,
    "doubt_recheck_days": 30,        # a year in doubt is looked up again after this
    "replace_unplayable": True,
    "remove_unplayable_without_replacement": False,   # a song is never lost silently: listed for review instead
    "swap_video_for_audio": True,
    "search_units": 10000,           # Data API search.list (100 units each; YouTube also caps searches at ~100 a day)
    "counterpart_lookups": 400,      # YouTube Music lookups (free) for replacements and audio tracks a night
    "year_lookup_minutes": 35,       # catalogue lookups for takes not yet verified under the current rules (~6-15 s each)
    "replacement_tolerance_seconds": 15,   # a replacement's length may differ from the dead copy's by this or 10%
    "max_removals_per_song": 8,      # more than this for one song is listed for review, not done
    "max_writes_per_run": 600,
    "ledger_keep": 20000,
    "shown": 500,                    # changes and review items written to site/data/cleanup.json
    "plan_shown": 1500,              # planned fixes written there (every kind first, the many duplicate cuts last)
}
WHY = {"deleted": "deleted from YouTube", "private": "private", "rejected": "upload rejected", "blocked": "blocked in the region",
       "embed": "the uploader does not allow it to play on other sites", "age": "age-restricted (will not play embedded)", "greyed": "greyed out on YouTube Music"}
CATS = ("undo", "moves", "trim", "dupes", "audio", "streamable", "dead")
SHOW_ORDER = ("undo", "moves", "streamable", "audio", "dead", "trim", "dupes")   # the plan as published: the rare kinds first, so every kind is seen
CAT_NAME = {"undo": "wrong replacements taken back", "trim": "extra copies trimmed", "dupes": "songs cut to one copy of each take", "audio": "videos swapped for the audio track",
            "streamable": "unplayable tracks swapped for a playable upload", "moves": "songs moved to their verified year", "dead": "unplayable tracks removed"}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("cleanup") or {})}


def pt_day(at: datetime | None = None) -> str:
    return (at or utcnow()).astimezone(PT).date().isoformat()


# ------------------------------------------------------------------ YouTube Data API, as the playlists' owner
class QuotaSpent(Exception):
    """The night's budget, or the project's daily quota, is spent: the rest is tomorrow's."""


class YouTubeError(Exception):
    pass


class YouTube:
    API = "https://www.googleapis.com/youtube/v3"
    TOKEN_URL = "https://oauth2.googleapis.com/token"

    def __init__(self, client_id: str, client_secret: str, refresh_token: str, budget: int, region: str = "US", session: requests.Session | None = None):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.budget, self.region, self.units = budget, region, 0
        self.session = session or requests.Session()
        self._token: str | None = None
        self._until = 0.0

    @classmethod
    def from_env(cls, budget: int, region: str = "US") -> YouTube | None:
        """The sign-in from the repository secrets: YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN, or the
        ytmusicapi OAuth sign-in already stored as YTMUSIC_OAUTH_CLIENT_ID / YTMUSIC_OAUTH_CLIENT_SECRET /
        YTMUSIC_OAUTH_JSON (ytmusicapi's oauth.json, which carries a refresh token for the same YouTube scope)."""
        env = lambda k: os.environ.get(k, "").strip()   # noqa: E731
        cid, secret, refresh = env("YT_CLIENT_ID"), env("YT_CLIENT_SECRET"), env("YT_REFRESH_TOKEN")
        if not (cid and secret and refresh):
            cid, secret, refresh = env("YTMUSIC_OAUTH_CLIENT_ID"), env("YTMUSIC_OAUTH_CLIENT_SECRET"), refresh_token_of(env("YTMUSIC_OAUTH_JSON"))
        return cls(cid, secret, refresh, budget=budget, region=region) if cid and secret and refresh else None

    def whoami(self) -> tuple[str, str]:
        """(channel id, channel name) the sign-in belongs to (1 unit)."""
        j = self.call("GET", "/channels", 1, params={"part": "snippet", "mine": "true"}) or {}
        ch = (j.get("items") or [{}])[0]
        return ch.get("id") or "", (ch.get("snippet") or {}).get("title") or ""

    def token(self) -> str:
        if self._token and time.monotonic() < self._until:
            return self._token
        r = self.session.post(self.TOKEN_URL, data={"client_id": self.client_id, "client_secret": self.client_secret,
                                                    "refresh_token": self.refresh_token, "grant_type": "refresh_token"}, timeout=30)
        if not r.ok:
            raise YouTubeError(f"the refresh token was refused ({r.status_code}: {r.text[:200]}) — run `python -m discovery cleanup --auth` again (SETUP.md)")
        j = r.json()
        self._token, self._until = j["access_token"], time.monotonic() + int(j.get("expires_in", 3600)) - 120
        return self._token

    def call(self, method: str, path: str, cost: int, *, params: dict | None = None, body: dict | None = None) -> dict | None:
        if self.units + cost > self.budget:
            raise QuotaSpent(f"tonight's budget of {self.budget:,} units is spent")
        r = None
        for attempt in range(4):
            r = self.session.request(method, f"{self.API}{path}", params=params, json=body, timeout=60,
                                     headers={"Authorization": f"Bearer {self.token()}"})
            if r.status_code == 401 and attempt == 0:
                self._token = None
                continue
            if r.status_code in (429, 500, 502, 503, 504) or (r.status_code == 403 and _reason(r) in ("rateLimitExceeded", "userRateLimitExceeded")):
                time.sleep(2 ** attempt)
                continue
            break
        assert r is not None
        self.units += cost
        if r.status_code == 403 and _reason(r) in ("quotaExceeded", "dailyLimitExceeded"):
            raise QuotaSpent("the project's YouTube quota for today is spent")
        if r.status_code == 404 and method == "DELETE":
            return None          # already gone: removed elsewhere since the reading
        if not r.ok:
            raise YouTubeError(f"{method} {path}: {r.status_code} {_reason(r)}: {_message(r)}")
        return r.json() if r.content else {}

    def playlist_rows(self, pid: str) -> list[dict]:
        rows: list[dict] = []
        token = None
        for _ in range(200):
            j = self.call("GET", "/playlistItems", 1, params={"part": "snippet,contentDetails", "playlistId": pid, "maxResults": 50, "pageToken": token}) or {}
            for it in j.get("items") or []:
                sn = it.get("snippet") or {}
                vid = (sn.get("resourceId") or {}).get("videoId")
                if vid:
                    rows.append({"item": it.get("id"), "videoId": vid, "position": sn.get("position", len(rows)), "title": sn.get("title") or "",
                                 "channel": sn.get("videoOwnerChannelTitle") or "", "added": sn.get("publishedAt")})
            token = j.get("nextPageToken")
            if not token:
                break
        return rows

    def videos(self, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        want = list(dict.fromkeys(i for i in ids if i))
        for i in range(0, len(want), 50):
            batch = want[i:i + 50]
            j = self.call("GET", "/videos", 1, params={"part": "snippet,contentDetails,status,statistics", "id": ",".join(batch), "maxResults": 50}) or {}
            for v in j.get("items") or []:
                out[v["id"]] = facts_of(v, self.region)
        # left out of an answer is not the same as gone: whatever is missing is asked for once more before it is called deleted
        gone = [v for v in want if v not in out]
        for i in range(0, len(gone), 50):
            j = self.call("GET", "/videos", 1, params={"part": "snippet,contentDetails,status,statistics", "id": ",".join(gone[i:i + 50]), "maxResults": 50}) or {}
            for v in j.get("items") or []:
                out[v["id"]] = facts_of(v, self.region)
        for vid in gone:
            out.setdefault(vid, {"missing": True})
        return out

    def holds(self, pid: str, vid: str) -> bool:
        """Is this video in this playlist right now?"""
        j = self.call("GET", "/playlistItems", 1, params={"part": "id", "playlistId": pid, "videoId": vid, "maxResults": 1}) or {}
        return bool(j.get("items"))

    def insert(self, pid: str, vid: str, position: int | None = None) -> str:
        snippet: dict[str, Any] = {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": vid}}
        if position is not None:
            snippet["position"] = position
        try:
            j = self.call("POST", "/playlistItems", 50, params={"part": "snippet"}, body={"snippet": snippet})
        except YouTubeError as exc:
            if position is None or "manualSortRequired" not in str(exc) and "invalidPlaylistItemPosition" not in str(exc):
                raise
            snippet.pop("position")
            j = self.call("POST", "/playlistItems", 50, params={"part": "snippet"}, body={"snippet": snippet})
        return (j or {}).get("id") or ""

    def delete(self, item: str) -> bool:
        return self.call("DELETE", "/playlistItems", 50, params={"id": item}) is not None

    def search(self, q: str, n: int = 10) -> list[str]:
        j = self.call("GET", "/search", 100, params={"part": "snippet", "q": q, "type": "video", "videoCategoryId": "10", "videoEmbeddable": "true",
                                                    "regionCode": self.region, "maxResults": n, "safeSearch": "none"}) or {}
        return [(it.get("id") or {}).get("videoId") for it in j.get("items") or [] if (it.get("id") or {}).get("videoId")]


def refresh_token_of(blob: str) -> str:
    """The refresh token inside ytmusicapi's oauth.json (or a bare token pasted as is)."""
    if not blob:
        return ""
    try:
        data = json.loads(blob)
    except ValueError:
        return blob if re.fullmatch(r"[\w./-]{20,}", blob) else ""
    return str((data or {}).get("refresh_token") or "") if isinstance(data, dict) else ""


def _reason(r: requests.Response) -> str:
    try:
        return ((r.json().get("error") or {}).get("errors") or [{}])[0].get("reason") or ""
    except Exception:  # noqa: BLE001
        return ""


def _message(r: requests.Response) -> str:
    try:
        return str((r.json().get("error") or {}).get("message") or "")[:200]
    except Exception:  # noqa: BLE001
        return r.text[:200]


def _seconds(iso: str | None) -> int | None:
    m = re.match(r"^P(?:\d+D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", iso or "")
    return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0) if m and iso and iso != "P0D" else None


_RELEASED_ON = re.compile(r"^Released on:\s*(\d{4})-\d{2}-\d{2}", re.M)


def credits_of(description: str | None) -> tuple[list[str], int | None]:
    """(the acts, the year of the label's release date) an audio track's description states: "Provided to YouTube by …",
    then "Title · Act · Act", later "Released on: 2019-05-10"."""
    lines = [x.strip() for x in str(description or "").splitlines() if x.strip()]
    if not lines or not lines[0].startswith("Provided to YouTube by"):
        return [], None
    acts = [p.strip() for p in lines[1].split(" · ")[1:] if p.strip()] if len(lines) > 1 else []
    m = _RELEASED_ON.search(str(description))
    return acts, int(m.group(1)) if m else None


# channels and rows that name nobody: "Release - Topic" is YouTube's for audio tracks it has no artist page for
_NOBODY = {"", "release", "various artists", "various", "va", "unknown", "unknown artist", "greatest hits", "deleted video", "private video"}


def nobody(artist: str | None) -> bool:
    return norm(artist) in _NOBODY and not re.search(r"[^\w\s.-]", str(artist or ""))      # "!!!" is somebody


def _act_keys(names) -> set[str]:
    out = set()
    for n in names:
        if nobody(n):
            continue
        for part in [n, *split_artists(n, strict=True)]:
            k = "".join(norm(part).split()) or str(part).strip().lower()
            if k:
                out.add(k)
    return out


def acts_of(artist: str | None, f: dict | None) -> set[str]:
    """Everybody an upload is credited to: the scan's artist, the audio track's own credits, its "- Topic" channel."""
    f = f or {}
    topic = [re.sub(r"\s*-\s*Topic$", "", f.get("channel") or "")] if f.get("topic") else []
    return _act_keys([artist or "", *(f.get("acts") or []), *topic])


def same_act(ours: set[str], f: dict) -> bool:
    """Is this upload by one of these acts? An audio track has to be credited to one (a spelling apart is the same act:
    "Djedotronic" / "Djedjotronic"); a video has to name one in its title or channel. Nobody known: no."""
    theirs = acts_of("", f)
    if any(a == b or (min(len(a), len(b)) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.8) for a in ours for b in theirs):
        return True
    if f.get("topic"):
        return False
    text = f"{f.get('title') or ''} {f.get('channel') or ''}"
    hay, words = "".join(norm(text).split()), norm(text).split()
    return any((a in hay) if len(a) > 3 else (a in words or a in text.lower().split()) for a in ours)


def facts_of(v: dict, region: str) -> dict:
    """What YouTube says about an upload, as the clean-up weighs it."""
    sn, cd, st = v.get("snippet") or {}, v.get("contentDetails") or {}, v.get("status") or {}
    rr = cd.get("regionRestriction") or {}
    blocked = region in rr["blocked"] if isinstance(rr.get("blocked"), list) else (region not in rr["allowed"] if isinstance(rr.get("allowed"), list) else False)
    channel = sn.get("channelTitle") or ""
    acts, label = credits_of(sn.get("description"))
    return {"acts": acts, "label": label, "title": sn.get("title") or "", "channel": channel, "topic": bool(re.search(r"\s-\sTopic$", channel)), "seconds": _seconds(cd.get("duration")),
            "published": sn.get("publishedAt"), "views": int((v.get("statistics") or {}).get("viewCount") or 0),
            "embeddable": st.get("embeddable") is not False, "private": st.get("privacyStatus") == "private",
            "rejected": st.get("uploadStatus") in ("rejected", "failed", "deleted"), "blocked": blocked,
            "age": (cd.get("contentRating") or {}).get("ytRating") == "ytAgeRestricted"}


def unplayable(f: dict | None) -> str:
    """Why an upload will not play in the site's player in the region ("" when it will)."""
    if not f:
        return ""
    for k, why in (("missing", "deleted"), ("private", "private"), ("rejected", "rejected"), ("blocked", "blocked"), ("age", "age")):
        if f.get(k):
            return why
    return "" if f.get("embeddable", True) else "embed"


# ------------------------------------------------------------------ the library
@dataclass
class Copy:
    year: str
    pid: str
    vid: str
    item: str | None
    pos: int
    artist: str
    title: str
    album: str | None = None
    seconds: int | None = None
    vtype: str | None = None
    added: str | None = None
    avail: bool = True
    facts: dict | None = None
    flag: str = ""                 # unplayable per the site's audit (ratings.json), for a plan made without the Data API
    _ed: dict | None = field(default=None, repr=False)

    @property
    def ed(self) -> dict:
        if self._ed is None:
            self._ed = edition_of(self.title)
        return self._ed

    @property
    def variation(self) -> str:
        return self.ed["variant"]

    @property
    def form(self) -> str:
        return self.ed["form"]

    @property
    def audio(self) -> bool:
        return self.vtype == ATV or bool(self.facts and self.facts.get("topic"))

    @property
    def why(self) -> str:
        return unplayable(self.facts) if self.facts is not None else (self.flag or ("greyed" if not self.avail else ""))

    @property
    def length(self) -> int | None:
        return (self.facts or {}).get("seconds") or self.seconds

    def ref(self) -> dict:
        return {"year": self.year, "playlistId": self.pid, "videoId": self.vid, "item": self.item, "position": self.pos, "title": self.title,
                "edition": self.ed["edition"], "take": self.ed["take"], "form": self.form, "audio": self.audio, "why": self.why or None,
                "album": self.album, "seconds": self.length}


def credit(title: str, channel: str) -> tuple[str, str]:
    """(artist, title) of a Data API row with no YouTube Music scan behind it: "Artist - Topic" names the act of an
    audio track; a video's title carries "Artist - Title"."""
    if re.search(r"\s-\sTopic$", channel or ""):
        return re.sub(r"\s*-\s*Topic$", "", channel), title
    m = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", title or "")
    return (m.group(1).strip(), m.group(2).strip()) if m else (channel or "", title or "")


def year_playlists(cfg: dict, profile: dict) -> dict[str, str]:
    found = {str(y): p for y, p in ((profile.get("youtube") or {}).get("years") or {}).items()}
    found.update({str(y): p for y, p in ((cfg.get("youtube_music") or {}).get("playlists") or {}).items()})
    return {y: p for y, p in found.items() if y.isdigit() and p}


def library_from_scan(profile: dict) -> list[Copy]:
    """The build's YouTube Music scan as copies (no item ids, no Data API facts): what the plan works from unsigned."""
    out = []
    for e in (profile.get("youtube") or {}).get("entries") or []:
        if e.get("videoId") and e.get("playlistId"):
            out.append(Copy(str(e.get("year") or ""), e["playlistId"], e["videoId"], None, int(e.get("position") or 0), e.get("artist") or "",
                            e.get("title") or "", e.get("album"), e.get("duration"), e.get("videoType"), None, e.get("avail") is not False))
    return out


def library_live(yt: YouTube, playlists: dict[str, str], profile: dict) -> list[Copy]:
    """Every row of every year playlist as it is now, named from the build's scan where it knows the row."""
    scan: dict[tuple[str, str], dict] = {}
    for e in (profile.get("youtube") or {}).get("entries") or []:
        scan.setdefault((e.get("playlistId") or "", e.get("videoId") or ""), e)
    out = []
    for year, pid in sorted(playlists.items(), reverse=True):
        for r in yt.playlist_rows(pid):
            e = scan.get((pid, r["videoId"])) or {}
            artist, title = (e.get("artist"), e.get("title")) if e.get("artist") and e.get("title") else credit(r["title"], r["channel"])
            out.append(Copy(year, pid, r["videoId"], r["item"], int(r["position"]), artist or "", title or "", e.get("album"), e.get("duration"),
                            e.get("videoType"), r.get("added"), e.get("avail") is not False))
    return out


@dataclass
class Song:
    key: str
    artist: str
    core: str
    copies: list[Copy]
    keys: set[str] = field(default_factory=set)   # every item key a copy of it answers to (for the curator's holds)

    def takes(self) -> dict[str, list[Copy]]:
        out: dict[str, list[Copy]] = defaultdict(list)
        for c in self.copies:
            out[c.variation].append(c)
        return dict(out)


def songs_of(copies: list[Copy]) -> list[Song]:
    groups: dict[tuple[str, str], list[Copy]] = defaultdict(list)
    for c in copies:
        # a row that names nobody is a song of its own: two of them sharing a title share nothing else
        groups[song_key(c.artist, c.title) if not nobody(c.artist) else (f"?{c.vid}", c.title)].append(c)
    out = []
    for cs in groups.values():
        first = min(cs, key=lambda c: (c.ed["edition"] != "original", len(c.title)))   # as profile.find_duplicates names the item
        core = first.ed["core"]
        out.append(Song(item_key(first.artist, core), first.artist, core, cs, {item_key(c.artist, c.ed["core"]) for c in cs} | {item_key(first.artist, core)}))
    return out


# ------------------------------------------------------------------ years
# a copy taken from a compilation ("Don't Go (\"Best Of\")") is not the original issue either
_COMPILATION = re.compile(r"\b(?:best\s+of|greatest\s+hits|the\s+hits|hits\s+collection|collection|anthology|essential|essentials|the\s+singles|singles\s+\d|retrospective|definitive)\b", re.I)


def _reissue_rank(c: Copy) -> int:
    """0 the original issue, 1 a deluxe / expanded edition or a compilation, 2 a remaster or reissue."""
    rank = {"": 0, "weak": 1, "strong": 2}[Y.reissue_of([c.title, c.album]).strength]
    return max(rank, 1 if _COMPILATION.search(f"{c.title} {c.album or ''}") else 0)


def lookup_title(song: Song, take: str, copies: list[Copy]) -> str:
    """What the catalogues are asked under: the song's base title for the original family, "Core (X Remix)" for a take of its own."""
    if take == "original":
        ri = Y.reissue_of([song.core] + [x for c in copies for x in (c.title, c.album)])
        return Y.base_title(song.core) if ri.strength else song.core
    best = next((c for c in copies if c.ed["take"]), copies[0])
    return f"{song.core} ({best.ed['take']})" if best.ed["take"] else best.title


def year_key(song: Song, take: str, copies: list[Copy]) -> str:
    return item_key(song.artist, song.core if take == "original" else lookup_title(song, take, copies))


def year_verdict(cache: dict, song: Song, take: str, copies: list[Copy]) -> dict:
    ri = Y.reissue_of([song.core] + [x for c in copies for x in (c.title, c.album)]) if take == "original" else None
    key = year_key(song, take, copies)
    entry = cache.get(key) or {}
    vd = Y.verdict(entry, ri, key)
    vd["source"] = Y.LABEL.get(vd["source"], vd["source"]) if vd["source"] else None
    if entry.get("discogs_url") and (entry.get("found") or {}).get("discogs"):
        vd["link"] = entry["discogs_url"]          # shown as "Data provided by Discogs" (its API terms)
    return vd


@dataclass
class History:
    """What the job itself has done (data/cleanup_log.json): the year the curator had filed a take in before a night moved
    it, and the rows the curator put back after a night had taken them out."""
    filed: dict[tuple[str, str], int] = field(default_factory=dict)
    removed: dict[tuple[str, str], str] = field(default_factory=dict)

    @classmethod
    def of(cls, ledger: list[dict]) -> History:
        h = cls()
        for e in ledger:
            if e.get("op") == "delete" and e.get("cat") == "moves" and str(e.get("year") or "").isdigit():
                k = (e.get("key") or "", e.get("take") or "original")
                day = str(e.get("at") or "")[:10]
                if k not in h.filed or h._day.get(k) == day:
                    h.filed[k] = min(int(e["year"]), h.filed.get(k, 9999))
                    h._day[k] = day
            row = (e.get("playlistId") or "", e.get("videoId") or "")
            if e.get("op") == "delete":
                h.removed[row] = str(e.get("at") or "")
            elif e.get("op") == "insert":
                h.removed.pop(row, None)
        return h

    _day: dict[tuple[str, str], str] = field(default_factory=dict, repr=False)

    def put_back(self, c: Copy) -> bool:
        at = self.removed.get((c.pid, c.vid))
        return bool(at and c.added and c.added[:19] > at[:19])


def judge_year(cache: dict, song: Song, take: str, copies: list[Copy], past: History | None = None) -> tuple[evidence.Judgement, dict]:
    """(where this take belongs, the cache entry that says so): every witness there is, given to evidence.judge."""
    key = year_key(song, take, copies)
    entry = cache.get(key) or {}
    if nobody(song.artist):
        return evidence.Judgement(why="nobody is credited with it"), entry
    if entry.get("v") != Y.CACHE_VERSION or entry.get("m") != Y.MATCH_VERSION or "dates" not in entry:
        return evidence.Judgement(why="not looked up under the current rules yet"), entry
    here = [int(c.year) for c in copies if c.year.isdigit()]
    filed = (past.filed.get((song.key, take)) if past else None) or min(here, default=0)
    added = min((c.added[:10] for c in copies if c.added), default=None)
    labels = [c.facts["label"] for c in copies if c.facts and c.facts.get("label")]
    return evidence.judge(entry.get("found"), filed=filed, variant=take, reissue=any(Y.reissue_of([c.title]).strength == "strong" for c in copies),
                          played=first_played(key), added=date.fromisoformat(added) if added else None, label=min(labels, default=None)), entry


def verify_years(songs: list[Song], cache: dict, cfg: dict, http, deadline: Deadline, past: History | None = None) -> int:
    """Catalogue lookups (years.lookup_track) for the takes not yet verified under the current rules: first the ones that
    may sit in the wrong year (the old evidence says so, or a past night moved them: remixes before originals), then
    songs held more than once, then the newest years; last, the verdicts one catalogue gave on its own and the years
    still in doubt after `doubt_recheck_days`."""
    past = past or History()
    today = utcnow().date()
    stale = (today - timedelta(days=int(settings(cfg)["doubt_recheck_days"] or 30))).isoformat()
    need = []
    for s in songs:
        for take, cs in s.takes().items():
            if nobody(s.artist):
                continue
            entry = cache.get(year_key(s, take, cs))
            old = Y.verdict(entry)
            suspect = bool(old["year"]) and any(c.year != str(old["year"]) for c in cs)
            moved = (s.key, take) in past.filed
            fresh = bool(entry) and entry.get("v") == Y.CACHE_VERSION and entry.get("m") == Y.MATCH_VERSION
            again = Y.worth_another_look(entry) or (suspect and str((entry or {}).get("at") or "9999") < stale)
            if fresh and not again and ("dates" in entry or not (suspect or moved)):
                continue
            need.append(((0 if take != "original" else 1) if (suspect or moved) else 3 if again else 2, 0 if len(s.copies) > 1 else 1, -max(int(c.year or 0) for c in cs), s, take, cs))
    need.sort(key=lambda t: t[:3])
    looked = 0
    for *_, s, take, cs in need:
        if deadline.expired:
            break
        title = lookup_title(s, take, cs)
        ri = Y.reissue_of([s.core] + [x for c in cs for x in (c.title, c.album)]) if take == "original" else Y.Reissue()
        try:
            key = year_key(s, take, cs)
            cache[key] = {**Y.looked_again(cache.get(key), Y.lookup_track(http, s.artist, title, cfg, reissue=bool(ri.strength))), "seen": today.isoformat(), "at": today.isoformat()}
        except Exception as exc:  # noqa: BLE001
            log.debug("year lookup failed for %s – %s: %s", s.artist, title, exc)
            continue
        looked += 1
        if looked % Y.FLUSH_EVERY == 0:
            Y._save_cache(cache, cfg)
    if looked:
        Y._save_cache(cache, cfg)
    log.info("cleanup: %d takes verified tonight, %d still waiting", looked, max(0, len(need) - looked))
    return looked


# ------------------------------------------------------------------ choosing the copy that stays
def official(c: Copy) -> bool:
    ch = norm((c.facts or {}).get("channel") or "")
    return c.audio or c.vtype in OFFICIAL_TYPES or "vevo" in ch or bool(norm(c.artist) and norm(c.artist) in ch)


def quality(c: Copy, held: set[str]) -> tuple:
    """What makes one copy of a take better than another, whatever year it is filed in (lowest first)."""
    plays = not c.why or f"unavkeep:{c.pid}:{c.vid}" in held
    return (0 if plays else 1, FORM_RANK.get(c.form, 3), 0 if c.audio else 1, _reissue_rank(c), 0 if official(c) else 1, 0 if (c.length or 999) >= 60 else 1)


def rank(c: Copy, target: str, held: set[str]) -> tuple:
    """The order a take's copies are kept in (lowest first): the best copy, then the one already in the right year,
    then the earliest year, then the one filed first. The order is the rule; reasons() says it in words."""
    return (*quality(c, held), 0 if c.year == target else 1, int(c.year or 9999), c.added or "~", c.pos, c.vid)


def reasons(keep: Copy, others: list[Copy]) -> list[str]:
    out = []
    if not keep.why and any(o.why for o in others):
        out.append("plays here and on the site (the others do not)")
    if keep.form == "regular" and any(o.form != "regular" for o in others):
        out.append("the regular version, not the " + " or ".join(sorted({'radio edit' if o.form == 'radio' else 'extended mix' for o in others if o.form != 'regular'})))
    elif keep.form == "extended" and any(o.form == "radio" for o in others):
        out.append("the extended mix: there is no regular version, and a radio edit only stays when it is all there is")
    if keep.audio and any(not o.audio for o in others):
        out.append("the audio track, not a video")
    if _reissue_rank(keep) == 0 and any(_reissue_rank(o) for o in others):
        out.append("the original issue, not a remaster or reissue")
    if official(keep) and any(not official(o) for o in others):
        out.append("an official upload")
    return out or ["the copy filed first"]


@dataclass
class Op:
    kind: str                      # "insert" | "delete"
    pid: str
    year: str
    vid: str
    item: str | None = None
    position: int | None = None
    why: str = ""


@dataclass
class Fix:
    key: str
    artist: str
    title: str
    take: str
    cat: str
    ops: list[Op]
    keep: dict
    why: list[str]
    stays: tuple[str, str] | None = None        # (playlist, video) that has to be there before the others go

    @property
    def units(self) -> int:
        return 50 * len(self.ops)


@dataclass
class Candidate:
    vid: str
    title: str
    facts: dict
    via: str


@dataclass
class Plan:
    fixes: list[Fix] = field(default_factory=list)
    review: list[dict] = field(default_factory=list)
    waiting: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    needs_audio: list[Copy] = field(default_factory=list)
    needs_replacement: list[tuple[Song, str, Copy]] = field(default_factory=list)


def _review(song: Song, take: str, issue: str, detail: str, copies: list[Copy], **extra) -> dict:
    extra = {k: v for k, v in extra.items() if v is not None}
    return {"key": song.key, "artist": song.artist, "title": song.core, "take": take, "issue": issue, "detail": detail, "copies": [c.ref() for c in copies], **extra}


def plan_song(song: Song, opts: dict, ctx: dict) -> tuple[list[Fix], list[dict]]:
    """What one song needs, take by take. ctx: holds, playlists {year: pid}, years cache, audio {vid: Candidate},
    replacements {vid: Candidate}, plan (to note what waits on a lookup)."""
    held: set[str] = ctx["holds"]
    plan: Plan = ctx["plan"]
    fixes, reviews = [], []
    keep_all = any(f"{k}|keep" in held for k in song.keys)
    marked = any(f"{k}|yearok" in held for k in song.keys)
    floor = int(ctx.get("first_year") or FIRST_YEAR)
    for take, copies in song.takes().items():
        # the mark is the song's, and was given for all its takes at once: a take the curator has since asked to have moved
        # is judged like any other
        year_ok = marked and not any(f"{k}|{take}" in ctx.get("reopened", ()) for k in song.keys)
        past: History = ctx.get("past") or History()
        if any(past.put_back(c) for c in copies):
            plan.waiting["put back by you: left alone"] += 1
            continue
        j, entry = judge_year(ctx["cache"], song, take, copies, past)
        target, move_note, link = "", "", entry.get("discogs_url") if "Discogs" in j.witnesses else None
        belongs = str(filing_year(j.year, floor)) if j.sure else ""          # 1979 holds everything released in 1979 or before
        settled = bool(belongs) and not year_ok and not keep_all
        if belongs and any(c.year != belongs for c in copies):
            when = f"{j.year}, filed in {belongs}" if str(j.year) != belongs else belongs
            if year_ok or keep_all:
                pass
            elif belongs not in ctx["playlists"]:
                settled = False
                reviews.append(_review(song, take, "no-playlist", f"released {when} ({j.why}), and there is no {belongs} playlist", copies, year=int(belongs), link=link))
            elif opts["move_to_verified_year"]:
                older = f"; released {j.year}: {belongs} holds everything from {belongs} and before" if str(j.year) != belongs else ""
                target, move_note = belongs, f"filed in {belongs}: {'its own release' if take != 'original' else 'the earliest release of the song'} ({j.why}{older})"
        elif not belongs and not year_ok and not keep_all:
            old = Y.verdict(entry)["year"]
            if "dates" not in entry and entry and old and any(c.year != str(filing_year(old, floor)) for c in copies):
                plan.waiting["years to be looked up under the current rules"] += 1
            elif "dates" in entry and old and any(c.year != str(filing_year(old, floor)) for c in copies):
                reviews.append(_review(song, take, "year-in-doubt", f"{j.why}: it stays where it is and is looked up again", copies, year=int(filing_year(old, floor) or old), link=link))
        if keep_all:
            continue
        ranked = sorted(copies, key=lambda c: rank(c, target or c.year, held))
        keep = ranked[0]
        target = target or keep.year
        why = reasons(keep, ranked[1:]) if len(ranked) > 1 else []
        final_vid, cat, swapped = keep.vid, "", None
        unav_held = f"unavkeep:{keep.pid}:{keep.vid}" in held
        if keep.why and not unav_held:
            cand = ctx["replacements"].get(keep.vid)
            if cand is None:
                plan.needs_replacement.append((song, take, keep))
                if not opts["replace_unplayable"] or ctx.get("final"):
                    if opts["remove_unplayable_without_replacement"] and ctx.get("final") and keep.vid in ctx.get("searched", set()):
                        ops = [Op("delete", c.pid, c.year, c.vid, c.item, why=f"will not play: {WHY.get(c.why, c.why)}, and nothing that plays was found") for c in copies]
                        fixes.append(Fix(song.key, song.artist, song.core, take, "dead", ops, keep.ref(), ["no playable upload of this take exists"]))
                    elif keep.vid in ctx.get("searched", set()):
                        reviews.append(_review(song, take, "no-replacement", f"will not play ({WHY.get(keep.why, keep.why)}) and no playable upload of this take was found", copies))
                    else:
                        plan.waiting["unplayable, searched for a replacement on a later night"] += 1
                continue
            final_vid, cat, swapped = cand.vid, "streamable", cand
            why = [f"the copy filed will not play ({WHY.get(keep.why, keep.why)}): replaced by {cand.title or cand.vid} ({cand.via})"] + why
        elif not keep.audio and (keep.vtype or keep.facts) and opts["swap_video_for_audio"] and f"unavkeep:{keep.pid}:{keep.vid}" not in held:
            cand = ctx["audio"].get(keep.vid)
            if cand is None and not ctx.get("final"):
                plan.needs_audio.append(keep)
            if cand is not None:
                final_vid, cat, swapped = cand.vid, "audio", cand
                why = ["the audio track of the video that was filed"] + why
        # the kept copy, in the target year: already there, or added
        target_pid = ctx["playlists"].get(target) if target != keep.year else keep.pid
        target_pid = target_pid or keep.pid
        kept_item = next((c for c in sorted(copies, key=lambda c: c.pos) if c.vid == final_vid and c.pid == target_pid), None)
        ops: list[Op] = []
        if kept_item is None:
            ops.append(Op("insert", target_pid, target, final_vid, position=keep.pos if keep.pid == target_pid else None,
                          why="added: " + ("; ".join(why) if why else move_note)))
        waits = lengths = 0
        for c in copies:
            if c is kept_item:
                continue
            if c.year != target and c is not keep and not settled:
                waits += 1          # a copy in another year says the year may be wrong: nothing goes until it is known
                continue
            if c is not keep and c.vid != final_vid and not c.why and c.form == keep.form and c.length and keep.length and c.length >= 60 and min(c.length, keep.length) < 0.6 * max(c.length, keep.length):
                lengths += 1        # two minutes and six are not one version, whatever their titles say
                continue
            if c.vid == final_vid and c.pid == target_pid:
                w = f"the same upload twice in {c.year}: one stays"
            elif c.vid == final_vid and move_note:
                w = f"moved to {target}: " + move_note
            elif c.vid == final_vid:
                w = f"the same upload filed in {c.year} too: the {target} copy stays"
            elif c.variation == take and c is keep and swapped:
                w = "replaced: " + ("its audio track is filed instead" if cat == "audio" else f"will not play ({WHY.get(c.why, c.why)})")
            elif c.why:
                w = f"will not play ({WHY.get(c.why, c.why)})"
            elif c.form != keep.form and FORM_RANK.get(c.form, 3) > FORM_RANK.get(keep.form, 3):
                w = f"the {'radio edit' if c.form == 'radio' else 'extended mix'}: the {keep.form} version stays"
            else:
                w = "another upload of the same take: " + (why[0] if why else "the best copy stays")
            ops.append(Op("delete", c.pid, c.year, c.vid, c.item, why=w))
        if lengths:
            plan.waiting["copies of very different lengths: both kept"] += 1
        if waits:
            plan.waiting["copies in two years, kept until the year is verified"] += 1
        if not ops:
            continue
        deletes = [o for o in ops if o.kind == "delete"]
        if len(deletes) > opts["max_removals_per_song"]:
            reviews.append(_review(song, take, "many-copies", f"{len(deletes)} copies would go: too many to remove at once", copies))
            continue
        if not cat:
            cat = "moves" if target_pid != keep.pid else ("trim" if all(o.vid == final_vid and o.pid == target_pid for o in deletes) else "dupes")
        if move_note and move_note not in why:
            why.append(move_note)
        fixes.append(Fix(song.key, song.artist, song.core, take, cat, ops, {**keep.ref(), "videoId": final_vid, "year": target,
                                                                            "replacement": swapped.title if swapped else None,
                                                                            **({"link": link} if move_note and link else {})}, why, (target_pid, final_vid)))
    return fixes, reviews


def make_plan(songs: list[Song], opts: dict, ctx: dict) -> Plan:
    plan = Plan()
    ctx = {**ctx, "plan": plan}
    for s in songs:
        f, r = plan_song(s, opts, ctx)
        plan.fixes.extend(f)
        plan.review.extend(r)
    plan.fixes.sort(key=lambda f: (CATS.index(f.cat), f.ops[0].year, f.artist.lower()))
    return plan


# ------------------------------------------------------------------ replacements and audio tracks
def wrong_replacements(ledger: list[dict], copies: list[Copy], yt: YouTube) -> list[Fix]:
    """Replacements a past night made with another act's song: the upload is still there, its credits and those of the row
    it replaced are both known and have nobody in common, and the two are not the same recording under another name
    (equal to the second). The curator's row goes back in its place; if it cannot play, the next night looks for its own."""
    here = {(c.pid, c.vid): c for c in copies}
    nights: dict[tuple, list[dict]] = defaultdict(list)
    for e in ledger:
        if e.get("cat") in ("streamable", "audio") and e.get("op") in ("insert", "delete"):
            nights[(str(e.get("at"))[:10], e.get("key"), e.get("take"))].append(e)
    pairs = []
    for es in nights.values():
        put = next((e for e in es if e["op"] == "insert"), None)
        took = next((e for e in es if e["op"] == "delete" and put and e["playlistId"] == put["playlistId"]), None)
        c = here.get((put["playlistId"], put["videoId"])) if put and took else None
        if c and c.facts and (c.pid, took["videoId"]) not in here:
            pairs.append((put, took, c))
    was = yt.videos([took["videoId"] for _, took, _ in pairs]) if pairs else {}
    out = []
    for put, took, c in pairs:
        f = was.get(took["videoId"]) or {}
        ours = acts_of(put.get("artist"), f)
        if f.get("missing") or not ours or not acts_of("", c.facts) and not c.facts.get("title") or same_act(ours, c.facts):
            continue
        if f.get("seconds") and c.facts.get("seconds") and abs(f["seconds"] - c.facts["seconds"]) <= 1:
            continue
        why = f"another act's song of the same title ({c.facts.get('channel') or '?'}): the row it replaced goes back"
        out.append(Fix(put.get("key") or "", put.get("artist") or "", put.get("title") or "", put.get("take") or "original", "undo",
                       [Op("insert", c.pid, c.year, took["videoId"], position=c.pos, why=why), Op("delete", c.pid, c.year, c.vid, c.item, why=why)],
                       {**c.ref(), "videoId": took["videoId"]}, [why]))
    return out


def _close(a: int | None, b: int | None, tol: int) -> bool:
    return a is None or b is None or abs(a - b) <= max(tol, 0.1 * b)


def gather_candidates(plan: Plan, yt: YouTube | None, cfg: dict, opts: dict, deadline: Deadline) -> tuple[dict[str, Candidate], dict[str, Candidate], set[str]]:
    """Replacements for takes with no playable copy and audio tracks for videos: YouTube Music first (free, cached in
    data/cache/counterparts.json with the build's own answers), a Data API search for the rest; every candidate is
    checked with videos.list to play here, embed, and be the same take."""
    from . import unavailable as U

    cache: dict[str, Any] = read_json(COUNTERPARTS, {})
    today = utcnow().date().isoformat()
    # each step its own share of the night, so the slow year lookups before them can never leave them none
    # (2026-11-30: the run's clock was spent before the first search, and 394 dead tracks waited)
    ytm_until = Deadline(float(opts.get("counterpart_minutes") or 8))
    search_until = Deadline(float(opts.get("search_minutes") or 10))
    want: dict[str, tuple[str, Copy, Song | None]] = {}
    for c in plan.needs_audio:
        want.setdefault(f"audio:{c.vid}", ("audio", c, None))
    for s, _take, c in plan.needs_replacement:
        want.setdefault(c.vid, ("replace", c, s))
    retry = int((cfg.get("resolve") or {}).get("counterpart_retry_days", 30))
    todo = [(k, v) for k, v in want.items()
            if U._due(cache.get(k), U.AUDIO_CACHE_VERSION if k.startswith("audio:") else U.CACHE_VERSION, utcnow().date(), retry)][: int(opts["counterpart_lookups"])]
    if todo:
        try:
            from .resolve import ytmusic
            ytm = ytmusic(cfg)
        except ImportError:
            ytm = None
            log.warning("cleanup: ytmusicapi is not installed; replacements come from the cache and the Data API search only")
        for k, (kind, c, _s) in todo if ytm else []:
            if deadline.expired or ytm_until.expired:
                break
            try:
                alt = (U.audio_side(ytm, {"videoId": c.vid, "artist": c.artist, "title": c.title, "album": c.album, "videoType": c.vtype}) if kind == "audio"
                       else U.find_counterpart(ytm, c.artist, c.title, c.vid))
            except Exception as exc:  # noqa: BLE001
                log.debug("counterpart lookup for %s failed: %s", k, exc)
                continue
            cache[k] = {"seen": today, "at": today, "alt": alt, "v": U.AUDIO_CACHE_VERSION if kind == "audio" else U.CACHE_VERSION,
                        **({"k": "audio"} if kind == "audio" else {"r": U.SEARCH_RULES})}
        write_json(COUNTERPARTS, cache, compact=True)
    named = {k: (cache.get(k) or {}).get("alt") for k in want}
    facts = yt.videos([a["videoId"] for a in named.values() if a and a.get("videoId")]) if yt else {}
    audio: dict[str, Candidate] = {}
    repl: dict[str, Candidate] = {}
    tol = int(opts["replacement_tolerance_seconds"])
    for k, (kind, c, _s) in want.items():
        a = named.get(k)
        if not a or not a.get("videoId"):
            continue
        f = facts.get(a["videoId"]) if yt else {"embeddable": True, "unverified": True}
        if f is None or unplayable(f):
            continue
        cand = Candidate(a["videoId"], a.get("title") or c.title, f, "YouTube Music")
        if yt and not same_act(acts_of(c.artist, c.facts), f):
            continue            # the same title by somebody else
        if kind == "audio":
            # the audio side of this video: the same take, never a shorter form of it, an audio track (an "- Topic"
            # upload), and not a different length by more than a video's intro and outro
            ed = edition_of(a.get("title") or c.title)
            if ((not yt or f.get("topic")) and ed["variant"] == c.variation and FORM_RANK.get(ed["form"], 3) <= FORM_RANK.get(c.form, 3)
                    and _close(f.get("seconds"), c.length, 45)):
                audio[c.vid] = cand
        elif same_recording(_uncredit(cand.title, c.artist), c.title) and _close(f.get("seconds"), c.length, tol):
            repl[c.vid] = cand
    # the Data API search for takes YouTube Music could not replace (100 units each, within the night's search budget).
    # Its answers are kept (data/cache/counterparts.json, "search:<video>") so a take is searched once and asked again
    # only after `resolve.counterpart_retry_days`; `searched` is what has really been searched, so only those are
    # listed as having no replacement — the rest wait for a later night's budget.
    spent, searched, recheck = 0, set(), []
    for s, take, c in plan.needs_replacement:
        row = cache.get(f"search:{c.vid}")
        if c.vid in repl or not row or U._due(row, 1, utcnow().date(), retry):
            continue
        if (row.get("alt") or {}).get("videoId"):
            recheck.append((c, row["alt"]))
        else:
            searched.add(c.vid)
    if yt and recheck:
        info = yt.videos([a["videoId"] for _, a in recheck])
        for c, a in recheck:
            f = info.get(a["videoId"])
            if f and not unplayable(f) and same_act(acts_of(c.artist, c.facts), f):
                repl[c.vid] = Candidate(a["videoId"], f["title"], f, "YouTube search")
            else:
                searched.discard(c.vid)          # the remembered answer no longer plays, or is another act's: searched again below
                cache.pop(f"search:{c.vid}", None)
    if yt and opts["replace_unplayable"]:
        for s, take, c in plan.needs_replacement:
            ours = acts_of(c.artist, c.facts)
            if not ours or c.vid in repl or c.vid in searched or spent + 101 > int(opts["search_units"]) or deadline.expired or search_until.expired:
                continue
            q = f"{c.artist} {lookup_title(s, take, [c])}"
            try:
                ids = [i for i in yt.search(q) if i != c.vid]
                spent += 100
                info = yt.videos(ids)
                spent += 1
            except (QuotaSpent, YouTubeError) as exc:
                # YouTube allows the project about 100 searches a day, apart from its unit quota ("Search Queries per
                # day"); the rest wait for the next night
                log.warning("cleanup: replacement search stopped: %s", exc)
                break
            ok = [(i, f) for i, f in info.items() if not unplayable(f) and same_recording(_uncredit(f["title"], c.artist), c.title)
                  and same_act(ours, f) and f.get("seconds") and _close(f["seconds"], c.length, tol)]
            ok.sort(key=lambda t: (not t[1]["topic"], not re.search(r"vevo|official", t[1]["channel"], re.I), -t[1]["views"]))
            if ok:
                repl[c.vid] = Candidate(ok[0][0], ok[0][1]["title"], ok[0][1], "YouTube search")
            else:
                searched.add(c.vid)
            # "r" marks a real search under the current rules: without it a miss counted as never searched and was
            # searched again every night, spending YouTube's separate search allowance (~100 a day) on the same tracks
            cache[f"search:{c.vid}"] = {"seen": today, "at": today, "v": 1, "r": U.SEARCH_RULES, "alt": {"videoId": ok[0][0]} if ok else None}
        write_json(COUNTERPARTS, cache, compact=True)
    log.info("cleanup: %d audio tracks and %d replacements found for %d videos and %d unplayable takes", len(audio), len(repl), len(plan.needs_audio), len(plan.needs_replacement))
    return audio, repl, searched


def _uncredit(title: str | None, artist: str) -> str:
    from .resolve import _uncredit as un
    return un(title, artist) or str(title or "")


# ------------------------------------------------------------------ writing
def execute(plan: Plan, yt: YouTube, opts: dict, copies: list[Copy], ledger: list[dict], deadline: Deadline) -> dict:
    """Run the fixes best value first: each take's kept copy added before its other copies are removed, every write
    logged with its reasons. Stops cleanly at the night's budget, the write cap or the deadline."""
    present: dict[str, set[str]] = defaultdict(set)      # what each playlist holds, kept in step with the writes
    for c in copies:
        present[c.pid].add(c.vid)
    done: dict[str, int] = defaultdict(int)
    writes, failed, stopped, touched = 0, 0, "", set()
    for fx in plan.fixes:
        if deadline.expired:
            stopped = "time"
            break
        if writes + len(fx.ops) > int(opts["max_writes_per_run"]):
            stopped = "write cap"
            break
        if yt.units + fx.units > yt.budget:
            stopped = "budget"
            continue
        try:
            # the copy that stays may have been taken out by hand since the reading: then nothing else goes
            if fx.stays and not any(o.kind == "insert" for o in fx.ops) and hasattr(yt, "holds") and not yt.holds(*fx.stays):
                log.info("cleanup: %s – %s: the copy to keep is no longer there; left for another night", fx.artist, fx.title)
                continue
            for op in fx.ops:
                if op.kind == "insert":
                    if op.vid in present[op.pid]:
                        continue          # filed there since the plan (another fix of this song): never a second copy
                    op.item = yt.insert(op.pid, op.vid, op.position)
                    present[op.pid].add(op.vid)
                else:
                    if not op.item:
                        continue
                    yt.delete(op.item)
                writes += 1
                touched.add(op.pid)
                ledger.append({"at": utcnow().isoformat(timespec="seconds"), "op": op.kind, "playlistId": op.pid, "year": op.year, "videoId": op.vid,
                               "item": op.item, "key": fx.key, "artist": fx.artist, "title": fx.title, "take": fx.take, "cat": fx.cat, "why": op.why})
            done[fx.cat] += 1
        except QuotaSpent as exc:
            stopped = str(exc)
            break
        except YouTubeError as exc:
            failed += 1
            log.warning("cleanup: %s – %s: %s", fx.artist, fx.title, exc)
            ledger.append({"at": utcnow().isoformat(timespec="seconds"), "op": "error", "key": fx.key, "artist": fx.artist, "title": fx.title, "why": str(exc)[:300]})
            if failed >= 15 and failed > sum(done.values()):
                stopped = f"errors: {exc}"
                break
    return {"done": dict(done), "writes": writes, "failed": failed, "stopped": stopped, "touched": sorted(touched)}


def confirm(yt: YouTube, ledger_tonight: list[dict], reread: dict[str, list[dict]]) -> list[dict]:
    """Read every playlist written to tonight again and check each write took: an added video is there, a removed
    item is gone. Anything else is reported (and listed for review on the tab)."""
    by_pid: dict[str, list[dict]] = defaultdict(list)
    for e in ledger_tonight:
        if e.get("op") in ("insert", "delete"):
            by_pid[e["playlistId"]].append(e)
    bad = []
    for pid, ops in by_pid.items():
        try:
            rows = reread[pid] = yt.playlist_rows(pid)
        except (QuotaSpent, YouTubeError) as exc:
            log.warning("cleanup: could not confirm %s: %s", pid, exc)
            continue
        vids, items = {r["videoId"] for r in rows}, {r["item"] for r in rows}
        for e in ops:
            if (e["op"] == "insert" and e["videoId"] not in vids) or (e["op"] == "delete" and e["item"] in items):
                bad.append(e)
    return bad


def repair(yt: YouTube, bad: list[dict], ledger: list[dict]) -> list[dict]:
    """Make the additions that did not take again: the copies they were to replace may be gone already. What is left."""
    left = []
    for e in bad:
        if e["op"] != "insert":
            left.append(e)
            continue
        try:
            item = yt.insert(e["playlistId"], e["videoId"], None)
            ledger.append({**e, "at": utcnow().isoformat(timespec="seconds"), "item": item, "why": "added again: the first time did not take; " + str(e.get("why") or "")})
        except (QuotaSpent, YouTubeError) as exc:
            log.warning("cleanup: could not add %s again: %s", e["videoId"], exc)
            left.append(e)
    return left


def after_writes(copies: list[Copy], reread: dict[str, list[dict]], playlists: dict[str, str], cands: dict[str, Candidate], yt: YouTube) -> list[Copy]:
    """The library as it stands after tonight's writes: the playlists written to as just read again, the rest as read
    at the start; a row that was added is named after the copy it replaced (same song) and checked like the others."""
    year_of = {p: y for y, p in playlists.items()}
    meta = {c.vid: c for c in copies}
    out = [c for c in copies if c.pid not in reread]
    unknown = [r["videoId"] for rows in reread.values() for r in rows if r["videoId"] not in meta and r["videoId"] not in cands]
    facts = yt.videos(unknown) if unknown else {}
    for pid, rows in reread.items():
        for r in rows:
            m, cd = meta.get(r["videoId"]), cands.get(r["videoId"])
            artist, title = (m.artist, m.title) if m else credit(r["title"], r["channel"])
            out.append(Copy(year_of.get(pid, m.year if m else ""), pid, r["videoId"], r["item"], int(r["position"]), artist, title, m.album if m else None,
                            m.seconds if m else (cd.facts.get("seconds") if cd else None), m.vtype if m else (ATV if cd and cd.facts.get("topic") else None),
                            r.get("added"), True, m.facts if m else (cd.facts if cd else facts.get(r["videoId"]))))
    return out


# ------------------------------------------------------------------ the run
HOLD_RE = re.compile(r"^(?:unavkeep:.*|.*\|(?:keep|yearok))$")


def load_holds() -> set[str]:
    """The curator's own decisions (data/ratings.json → cleanup.holds): "<song>|keep" keep every copy as it is,
    "<song>|yearok" the year is right as filed, "unavkeep:<playlist>:<video>" keep this row (the video, or a track
    that will not play). The site's older marks ("|ok", "unav:…") are not decisions: the browser's auto-clean wrote
    most of them by itself — every original + radio edit marked fine (2,062 on 2026-11-30), every swap noted (6,315) —
    so they are left out, or they would keep exactly the radio edits the rules remove."""
    data = read_json(RATINGS_PATH, {}) or {}
    marks = ((data.get("cleanup") or {}).get("holds") or []) if isinstance(data, dict) else []
    holds = {m for m in marks if isinstance(m, str) and HOLD_RE.match(m)}
    if len(holds) < len(marks):
        log.info("cleanup: %d curator holds; %d older automatic marks ignored", len(holds), len(marks) - len(holds))
    return holds


def load_reopened() -> set[str]:
    """Takes ("<song>|<take>") whose "the year is right" mark the curator has withdrawn: on 2027-01-02 they asked for the
    remixes filed at their original's year to be moved, and most carried that mark from when the job still asked."""
    data = read_json(REOPENED_PATH, {}) or {}
    return {str(t) for t in data.get("takes") or []} if isinstance(data, dict) else set()


def audit_rows() -> list[dict]:
    """What the site's playability audit found (ratings.json → `unplayable`): the plan's facts when it cannot ask
    YouTube. Most of these rows are not in the build's YouTube Music scan at all — YouTube Music hides a track blocked
    in the region (2026-11-28: 412 of 416) — which is why the nightly run reads the playlists through the Data API."""
    data = read_json(RATINGS_PATH, {}) or {}
    return [u for u in ((data.get("unplayable") or {}) if isinstance(data, dict) else {}).values() if isinstance(u, dict) and u.get("videoId")]


def refresh_reports(profile: dict, copies: list[Copy], cfg: dict) -> dict:
    """The tab's reports rewritten from tonight's reading (so it lists what is left, not what was): the scan's
    entries replaced, the duplicate report and the unplayable report recomputed from the cache (no lookups), and
    feed.json's counts brought in step."""
    from .profile import find_duplicates
    from .unavailable import build_report

    entries = [{"year": c.year, "playlistId": c.pid, "position": c.pos, "videoId": c.vid, "artist": c.artist, "title": c.title, "avail": not c.why,
                **({"unplayable": c.why} if c.why else {}), "album": c.album, "duration": c.length, "videoType": c.vtype or (ATV if c.audio else None)} for c in copies]
    yt_meta = profile.setdefault("youtube", {})
    yt_meta["entries"], yt_meta["checked_at"] = entries, utcnow().isoformat()
    write_json(PROFILE_PATH, profile, compact=True)
    dups = find_duplicates(entries)
    quiet = {**cfg, "resolve": {**(cfg.get("resolve") or {}), "max_duplicate_year_lookups_per_run": 0, "counterparts_per_run": 0}}
    Y.annotate_duplicate_years(dups, quiet, None)
    kinds: dict[str, int] = {}
    for d in dups:
        for k in d.get("kinds") or []:
            kinds[k] = kinds.get(k, 0) + 1
    write_json(SITE_DATA_DIR / "duplicates.json", {"version": 2, "checked_at": yt_meta["checked_at"], "count": len(dups), "kinds": kinds, "duplicates": dups}, compact=True)
    unav = build_report(profile, quiet, Deadline(0.001))
    feed_path = SITE_DATA_DIR / "feed.json"
    feed = read_json(feed_path, None)
    if isinstance(feed, dict) and isinstance(feed.get("youtube"), dict):
        feed["youtube"].update({"duplicates_count": len(dups), "duplicates_kinds": kinds, "duplicates_checked_at": yt_meta["checked_at"],
                                "unavailable_count": unav["count"], "unavailable_with_alt": unav["with_counterpart"], "unavailable_pending": unav["pending"],
                                "video_count": unav.get("video", 0), "video_with_audio": unav.get("video_with_audio", 0), "video_pending": unav.get("video_pending", 0)})
        write_json(feed_path, feed, compact=True)
    return {"duplicates": len(dups), "unplayable": unav["count"], "videos": unav.get("video", 0)}


def check_sign_in(yt: YouTube, cfg: dict, profile: dict) -> str:
    """"ok" when the sign-in works and belongs to the channel that owns the year playlists; otherwise why not. A
    sign-in for another account is never used to write, whatever it is allowed to do."""
    want = str(((cfg.get("youtube_music") or {}).get("channel_id")) or (profile.get("youtube") or {}).get("channel") or "")
    try:
        got, name = yt.whoami()
    except (QuotaSpent, YouTubeError, requests.RequestException) as exc:
        log.error("cleanup: the YouTube sign-in does not work: %s", exc)
        return f"refused: {str(exc)[:200]}"
    state = read_json(STATE_PATH, {}) or {}
    state["channel_name"] = name
    write_json(STATE_PATH, state)
    if want and got != want:
        log.error("cleanup: the sign-in is for %s (%s), not the channel that owns the playlists (%s): nothing is written", name, got, want)
        return f"wrong channel: signed in as {name or got}, the playlists belong to {want}"
    log.info("cleanup: signed in as %s", name or got)
    return "ok"


def run(cfg: dict, *, force: bool = False, plan_only: bool = False, manual: bool = True, http: Http | None = None, yt: YouTube | None = None) -> dict:
    """One night's clean-up. `manual` is a run started by hand (Actions → Cleanup, or the command line): the automatic
    runs (after the feed build, the fallback schedule) only plan until a manual run has written once ("armed"), so the
    first writes always follow a plan the curator has had the chance to read."""
    opts = settings(cfg)
    today = pt_day()
    if not opts["enabled"]:
        log.info("cleanup: switched off (cleanup.enabled)")
        return {}
    ycfg = cfg.get("youtube_music") or {}
    region = str(ycfg.get("region") or "US")
    yt = yt if yt is not None else YouTube.from_env(int(opts["units_per_run"]), region)
    sign_in = check_sign_in(yt, cfg, read_json(PROFILE_PATH, {}) or {}) if yt else "not set up"
    state = read_json(STATE_PATH, {}) or {}
    armed = bool(state.get("armed"))
    if sign_in == "ok" and not plan_only and not manual and not armed:
        log.info("cleanup: signed in, but not started yet — automatic runs only plan until Actions → Cleanup is run once by hand")
    # a working sign-in always reads (the playlists as they are, every video checked, replacements searched): a plan
    # made from it is the plan a writing night would carry out. It writes only when that is allowed: not plan only,
    # started by hand or armed by an earlier run by hand
    reader = yt if sign_in == "ok" else None
    yt = reader if reader and not plan_only and (manual or armed) else None
    if yt and state.get("last_day") == today and not force:
        log.info("cleanup: already ran for %s (Pacific quota day); --force runs it again", today)
        return {}
    deadline = Deadline(float(opts.get("time_budget_minutes") or 50))
    profile = read_json(PROFILE_PATH, {}) or {}
    playlists = year_playlists(cfg, profile)
    holds = load_holds()
    mode = "live" if yt else "plan"
    try:
        copies = library_live(reader, playlists, profile) if reader else library_from_scan(profile)
        if not reader:
            have = {(c.pid, c.vid): c for c in copies}
            for u in audit_rows():
                k = (str(u.get("playlistId")), str(u["videoId"]))
                if k in have:
                    have[k].flag = str(u.get("why") or "dead")
                else:
                    copies.append(Copy(str(u.get("year") or ""), k[0], k[1], None, int(u.get("position") or 0), u.get("artist") or "", u.get("title") or "",
                                       flag=str(u.get("why") or "dead")))
        if reader and opts["lookup_every_copy"]:
            facts = reader.videos([c.vid for c in copies])
            for c in copies:
                c.facts = facts.get(c.vid)
                if nobody(c.artist) and c.facts and c.facts.get("acts"):
                    c.artist = c.facts["acts"][0]          # "Release - Topic" names nobody; the track's own credits do
    except (QuotaSpent, YouTubeError) as exc:
        log.error("cleanup: could not read the playlists: %s", exc)
        raise
    songs = songs_of(copies)
    cache = Y._load_cache()
    ledger: list[dict] = read_json(LEDGER_PATH, []) or []
    past = History.of(ledger)
    minutes = float(opts["year_lookup_minutes"] or 0)
    http = http or Http("cleanup", ttl_hours=72)
    looked = verify_years(songs, cache, cfg, http, Deadline(minutes), past) if minutes > 0 else 0
    if looked and hasattr(http, "save"):
        http.save()
    ctx = {"holds": holds, "playlists": playlists, "cache": cache, "audio": {}, "replacements": {}, "first_year": first_year(cfg), "past": past, "reopened": load_reopened()}
    first = make_plan(songs, opts, ctx)
    audio, repl, searched = gather_candidates(first, reader, cfg, opts, deadline)
    plan = make_plan(songs, opts, {**ctx, "audio": audio, "replacements": repl, "searched": searched, "final": True})
    if reader:
        undo = wrong_replacements(ledger, copies, reader)
        keys = {(f.key, f.take) for f in undo}
        plan.fixes = undo + [f for f in plan.fixes if (f.key, f.take) not in keys]
    n0 = len(ledger)
    result = {"done": {}, "writes": 0, "failed": 0, "stopped": "", "touched": []}
    bad: list[dict] = []
    if yt and not plan_only:
        result = execute(plan, yt, opts, copies, ledger, deadline)
        tonight = ledger[n0:]
        reread: dict[str, list[dict]] = {}
        bad = confirm(yt, tonight, reread) if tonight else []
        if bad:
            bad = repair(yt, bad, ledger)
            for pid in {e["playlistId"] for e in ledger[n0:] if e.get("op") == "insert"} & set(reread):
                reread[pid] = yt.playlist_rows(pid)
        if reread:
            copies = after_writes(copies, reread, playlists, {x.vid: x for x in list(audio.values()) + list(repl.values())}, yt)
        if tonight:
            write_json(LEDGER_PATH, ledger[-int(opts["ledger_keep"]):], compact=True)
        state.update({"last_day": today, "last_at": utcnow().isoformat(), "units": yt.units, "armed": True})
        write_json(STATE_PATH, state)
    counts = refresh_reports(profile, copies, cfg) if reader else {}   # the tab's reports from tonight's reading
    pending: dict[str, int] = defaultdict(int)
    done_keys = {(e.get("key"), e.get("take")) for e in ledger[n0:]}
    for f in plan.fixes:
        if (f.key, f.take) not in done_keys:
            pending[f.cat] += 1
    report = {
        "version": 1, "generated_at": utcnow().isoformat(), "day": today, "mode": mode, "sign_in": sign_in, "channel": state.get("channel_name"), "armed": bool(state.get("armed")), "read_live": reader is not None, "units": reader.units if reader else 0, "budget": int(opts["units_per_run"]),
        "library": {"rows": len(copies), "songs": len(songs), "takes": sum(len(s.takes()) for s in songs), "checked": sum(1 for c in copies if c.facts is not None),
                    "unplayable": sum(1 for c in copies if c.why), "videos": sum(1 for c in copies if not c.audio)},
        "years": {"looked_tonight": looked, "verified": sum(1 for s in songs for t, cs in s.takes().items() if judge_year(cache, s, t, cs, past)[0].sure)},
        "done": result["done"], "writes": result["writes"], "failed": result["failed"], "stopped": result["stopped"],
        "unconfirmed": bad[:50], "pending": dict(pending), "waiting": dict(plan.waiting),
        "categories": CAT_NAME, "holds": len(holds), "after": counts,
        "changes": [e for e in ledger[n0:]][-int(opts["shown"]):] if yt else [],
        "plan_counts": dict(pending),
        "plan": [{"key": f.key, "artist": f.artist, "title": f.title, "take": f.take, "cat": f.cat, "units": f.units, "keep": f.keep, "why": f.why,
                  "ops": [{"op": o.kind, "year": o.year, "videoId": o.vid, "why": o.why} for o in f.ops]}
                 for f in sorted(plan.fixes, key=lambda f: SHOW_ORDER.index(f.cat)) if (f.key, f.take) not in done_keys][: int(opts["plan_shown"])],
        "review": plan.review[: int(opts["shown"])], "review_count": len(plan.review),
        "recent": [e for e in ledger if e.get("op") in ("insert", "delete")][-int(opts["shown"]):],
    }
    write_json(REPORT_PATH, report, compact=True)
    log.info("cleanup (%s): %s · %d writes, %d failed, %d units%s · %d left for later nights, %d left as they are",
             mode, " · ".join(f"{n} {CAT_NAME[k]}" for k, n in result["done"].items()) or "nothing written", result["writes"], result["failed"],
             yt.units if yt else 0, f" · stopped: {result['stopped']}" if result["stopped"] else "", sum(pending.values()), len(plan.review))
    return report


# ------------------------------------------------------------------ one-time sign-in (device flow)
def authorize(client_id: str, client_secret: str, *, store: bool = False, cfg: dict | None = None) -> str:
    """Google's device flow for the YouTube scope: a code to enter at google.com/device with the account that owns
    the playlists. Needs an OAuth client of type "TVs and Limited Input devices" (the YTMUSIC_OAUTH_CLIENT_ID one is).

    store=False (a terminal): prints the refresh token to paste into the YT_REFRESH_TOKEN secret.
    store=True (the Connect YouTube workflow): never prints it — saves it as the YTMUSIC_OAUTH_JSON repository secret
    with ADMIN_PAT (a fine-grained token with Secrets: read and write on this repository), then checks the sign-in
    belongs to the channel that owns the year playlists."""
    r = requests.post("https://oauth2.googleapis.com/device/code", data={"client_id": client_id, "scope": "https://www.googleapis.com/auth/youtube"}, timeout=30)
    if not r.ok:
        raise SystemExit(f"Google refused the sign-in request ({r.status_code}: {r.text[:300]}). The OAuth client must be of type "
                         "'TVs and Limited Input devices' (SETUP.md §4).")
    d = r.json()
    url, code = d.get("verification_url") or "https://www.google.com/device", d["user_code"]
    print(f"\n{'=' * 64}\n  CONNECT YOUTUBE FOR THE NIGHTLY CLEAN-UP\n\n  1. Open {url}\n  2. Enter the code   {code}\n"
          f"  3. Sign in as the account (or brand channel) that owns the year playlists, and allow access.\n{'=' * 64}\n", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"## Connect YouTube\n\nOpen **{url}** and enter the code **`{code}`**, then sign in as the account that owns the year playlists.\n\n")
    interval, until = int(d.get("interval", 5)), time.time() + min(int(d.get("expires_in", 900)), 900)
    tok: dict = {}
    while time.time() < until:
        time.sleep(interval)
        j = requests.post("https://oauth2.googleapis.com/token", data={"client_id": client_id, "client_secret": client_secret, "device_code": d["device_code"],
                                                                     "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, timeout=30).json()
        if j.get("refresh_token"):
            tok = j
            break
        if j.get("error") == "slow_down":
            interval += 5
        elif j.get("error") != "authorization_pending":
            raise SystemExit(f"sign-in failed: {j.get('error')}: {j.get('error_description', '')}")
    if not tok:
        raise SystemExit("Timed out waiting for the sign-in: run it again.")
    yt = YouTube(client_id, client_secret, tok["refresh_token"], budget=10)
    verdict = check_sign_in(yt, cfg or {}, read_json(PROFILE_PATH, {}) or {})
    if not store:
        print("Store this as the repository secret YT_REFRESH_TOKEN:\n\n" + tok["refresh_token"] + "\n")
    else:
        admin, repo = os.environ.get("ADMIN_PAT", "").strip(), os.environ.get("GITHUB_REPOSITORY", "")
        if not admin or not repo:
            raise SystemExit("ADMIN_PAT is not set, so the sign-in could not be saved: add it (SETUP.md §4) and run this again.")
        blob = json.dumps({"refresh_token": tok["refresh_token"], "scope": tok.get("scope"), "token_type": tok.get("token_type"), "saved_at": utcnow().isoformat()})
        import subprocess
        subprocess.run(["gh", "secret", "set", "YTMUSIC_OAUTH_JSON", "--repo", repo, "--body", blob], check=True, env=dict(os.environ, GH_TOKEN=admin))
        print("Saved as the repository secret YTMUSIC_OAUTH_JSON.")
    if verdict != "ok":
        raise SystemExit(f"The sign-in works, but the nightly run will not write with it: {verdict}. Run this again and pick the channel that owns the playlists.")
    print(f"Signed in as {(read_json(STATE_PATH, {}) or {}).get('channel_name') or 'the playlists owner'}: the nightly clean-up can write from tonight.")
    return tok["refresh_token"]
