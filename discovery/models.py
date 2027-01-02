"""Data model for a discovered item (a track or release)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from .util import earliest_iso, format_credit, format_title, iso_start, item_key, norm, norm_track, parse_credit


@dataclass
class Item:
    artist: str
    title: str                       # track title, or release title if `kind == "release"`
    kind: str = "track"              # "track" | "release"
    featuring: list[str] = field(default_factory=list)   # Rohn Standard Notation parts (see util.parse_credit)
    remixer: str | None = None
    remix_kind: str | None = None
    release: str | None = None       # album/EP name when known
    release_type: str | None = None  # Album / EP / Single
    release_date: date | None = None # the day a source states (date_kind "release") or noticed it ("sighting"); the official date is `released`
    stated: dict[str, str] = field(default_factory=dict)   # every release date a source stated, by source, as precisely as it was ("2026-12")
    stated_year: int | None = None   # the source knows only a year (YouTube Music artist page); a release_date beats it
    date_kind: str = "release"       # "release" = the source states the release date; "sighting" = post/upload/airplay date
    tags: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)   # {"bandcamp": url, "musicbrainz": url, ...}
    artwork: str | None = None
    artist_mbids: list[str] = field(default_factory=list)
    listen_count: int = 0
    editorial: bool = False          # surfaced by a curated human feed
    blurb: str | None = None
    backfill: bool = False           # an older release pulled in because the current timeframe ran thin (build.py)
    # the official release date (release_dates.settle): "2026-12-18", or as much of it as anyone knows, always inside `year`
    released: str | None = None
    released_source: str | None = None
    released_confidence: str | None = None  # "high" (two catalogues, or MusicBrainz) | "medium" (one) | "low"
    date_doubt: str | None = None           # what contradicts the date; a doubted song is never counted as new
    date_checked: bool = False              # somebody other than the source that found it was asked
    tier: str | None = None                 # the share of the day it counts toward (recency.py): "2w" | "3m" | "1y" | "older"
    rank: int | None = None                 # its place by relevance with the shares kept: the first N are the site's shortlist
    # filled in by resolve/score
    year: int | None = None                 # best year for filing into "<year> | Indie Discotheque"
    year_source: str | None = None          # "musicbrainz-recording" | "release-date" | "youtube" | "unknown"
    year_confidence: str | None = None      # "high" | "medium" | "low"
    year_evidence: list[str] = field(default_factory=list)   # every year the catalogues reported, e.g. "MusicBrainz recording: 2009"
    original_year: int | None = None        # set when MusicBrainz knows an earlier release than the feed date (reissue)
    reissue_year: int | None = None         # a remaster / reissue / anniversary edition: the year of that reissue (years.py)
    youtube: dict[str, Any] | None = None
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    matched_artist: str | None = None
    match_kind: str | None = None    # "direct" | "saved" | "similar" | "genre" | None
    affinity: float | None = None    # the matched profile artist's affinity (0–1): learn.py bands it with the kind
    station_plays: int | None = None  # the act's all-time plays on the station's Last.fm (history.py); None when unknown
    carried: str | None = None       # the day an unrated card was first shown, when it is carried over to a later day (carryover.py)
    similar_to: list[str] = field(default_factory=list)   # "Artist – Title" of the station's songs Last.fm says this one is like
    fit: float = 0.0                 # how strongly (summed match, weighted by the seeds): sources/lastfm_similar.py
    from_kept: str | None = None     # the release a song you kept is on, when this is another song from it (sources/kept_releases.py)
    arrived: date | None = None      # the day the artist watch first saw this release on an act's page it had already read (sources/ytmusic_artists.py)
    newcomer: bool = False           # an act new to the station, in the day's newcomer share (newcomers.py)
    keep_p: float | None = None      # how likely the card is to be kept (model.py); None when no model ranked the day
    long_shot: bool = False          # under the day's bar, shown anyway: one of the few that keep the model honest (build.quality_day)

    def __post_init__(self) -> None:
        if self.release_date and self.date_kind == "release" and not self.stated:
            self.stated = {(self.sources[0].split(":")[0] if self.sources else "source"): self.release_date.isoformat()}

    def normalize_credit(self) -> Item:
        """Apply Rohn Standard Notation: pull feat./remix info out of raw artist + title into fields."""
        p = parse_credit(self.artist, self.title)
        if p["artist"]:
            self.artist = p["artist"]
        self.title = p["title"] or self.title
        for f in p["featuring"]:
            if f.lower() not in {x.lower() for x in self.featuring}:
                self.featuring.append(f)
        self.remixer = self.remixer or p["remixer"]
        self.remix_kind = self.remix_kind or p["remix_kind"]
        return self

    def new_since(self) -> date | None:
        """The day this release came out, as well as anyone knows: the settled date, else the one a source states, else the
        day it appeared on the act's YouTube Music page. A sighting (a blog post, a radio play) says nothing: None."""
        if self.released and len(self.released) == 10:
            return iso_start(self.released)
        return self.release_date if self.release_date and self.date_kind == "release" else self.arrived

    @property
    def display_title(self) -> str:
        return format_title(self.title, self.featuring, self.remixer, self.remix_kind)

    @property
    def display(self) -> str:
        return format_credit(self.artist, self.title, self.featuring, self.remixer, self.remix_kind)

    @property
    def key(self) -> str:
        # featured-artist spelling must not split duplicates, but a remix is a different track
        return item_key(self.artist, format_title(self.title, None, self.remixer, self.remix_kind))

    @property
    def artist_norm(self) -> str:
        return norm(self.artist)

    @property
    def title_norm(self) -> str:
        return norm_track(self.title)

    def merge(self, other: Item) -> None:
        """Fold another sighting of the same item into this one."""
        for s in other.sources:
            if s not in self.sources:
                self.sources.append(s)
        for t in other.tags:
            if t not in self.tags:
                self.tags.append(t)
        for k, v in other.links.items():
            self.links.setdefault(k, v)
        for m in other.artist_mbids:
            if m not in self.artist_mbids:
                self.artist_mbids.append(m)
        self.artwork = self.artwork or other.artwork
        self.release = self.release or other.release
        self.release_type = self.release_type or other.release_type
        self.blurb = self.blurb or other.blurb
        self.editorial = self.editorial or other.editorial
        self.listen_count = max(self.listen_count, other.listen_count)
        for k, v in other.stated.items():
            self.stated[k] = earliest_iso([self.stated.get(k), v]) or v
        # a real release date always beats a blog-post / upload sighting date; of two release dates the first release
        # counts (a re-delivery is not a new song), of two sightings the latest
        if other.release_date and (not self.release_date or (other.date_kind == "release" and self.date_kind != "release")
                                   or (other.date_kind == self.date_kind
                                       and (other.release_date < self.release_date if self.date_kind == "release" else other.release_date > self.release_date))):
            self.release_date, self.date_kind = other.release_date, other.date_kind
        for f in other.featuring:
            if f.lower() not in {x.lower() for x in self.featuring}:
                self.featuring.append(f)
        self.remixer = self.remixer or other.remixer
        self.remix_kind = self.remix_kind or other.remix_kind
        self.stated_year = self.stated_year or other.stated_year
        for x in other.similar_to:
            if x not in self.similar_to:
                self.similar_to.append(x)
        self.fit = max(self.fit, other.fit)
        self.from_kept = self.from_kept or other.from_kept
        self.arrived = min((d for d in (self.arrived, other.arrived) if d), default=None)
        self.backfill = self.backfill and other.backfill    # a fresh sighting of an older release makes it current
        if self.kind == "release" and other.kind == "track":
            self.kind = "track"
            self.title = other.title

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["id"] = self.key
        d["display_title"] = self.display_title
        d["display"] = self.display
        d["release_date"] = self.release_date.isoformat() if self.release_date else None
        d["arrived"] = self.arrived.isoformat() if self.arrived else None
        d["score"] = round(self.score, 3)
        return d
