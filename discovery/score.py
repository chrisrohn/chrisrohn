"""Merge duplicate sightings and score items against the taste profile."""
from __future__ import annotations

import math
from datetime import date

from . import newcomers
from .learn import adjustment, exploration
from .models import Item
from .util import log, norm, split_artists


def dedupe(items: list[Item]) -> list[Item]:
    by_key: dict[str, Item] = {}
    # secondary index so a "release" from ListenBrainz and a "track" from a blog for the same artist+album merge
    by_artist_release: dict[tuple[str, str], Item] = {}
    for it in items:
        k = it.key
        if k in by_key:
            by_key[k].merge(it)
            continue
        ar = (it.artist_norm, norm(it.release) if it.release else "")
        if ar[1] and ar in by_artist_release and it.kind == "release":
            by_artist_release[ar].merge(it)
            continue
        by_key[k] = it
        if ar[1] and not it.from_kept:      # another song from a release is not the release: the album's own card must not fold into it
            by_artist_release.setdefault(ar, it)
    return list(by_key.values())


def _match_artist(it: Item, profile: dict) -> tuple[dict | None, str | None]:
    artists = profile["artists"]
    mbid_index = profile.get("mbid_index") or {}
    for m in it.artist_mbids:
        n = mbid_index.get(m)
        if n and n in artists:
            return artists[n], artists[n]["kind"]
    n = norm(it.artist)
    if n in artists:
        return artists[n], artists[n]["kind"]
    # a collaboration credit: each named act counts, but only when the credit is unambiguously split ("A & B",
    # "A feat. B"), never on "and" / "with" / "x", and never for a one-letter fragment
    for c in split_artists(it.artist, strict=True):
        cn = norm(c)
        if len(cn) > 1 and cn != n and cn in artists:
            return artists[cn], artists[cn]["kind"]
    return None, None


def score_items(items: list[Item], profile: dict, cfg: dict) -> list[Item]:
    r = cfg["ranking"]
    w = r["weights"]
    fresh_days = float(r.get("freshness_days", 60))
    undated = float(r.get("undated_freshness", 0.2))   # no date at all: less than anything released recently
    tags_w: dict[str, float] = profile["tags"]
    learned = profile.get("learned")
    history = profile.get("history")     # a StationHistory (build.py loads it); absent or empty: no opinion
    model = profile.get("model")         # a KeepModel (model.py) when one earned its place today; else the score below ranks
    today = date.today()

    for it in items:
        reasons: list[str] = []
        s = 0.0
        entry, kind = _match_artist(it, profile)
        it.matched_artist = it.match_kind = it.affinity = None
        if entry:
            it.matched_artist = entry["name"]
            it.match_kind = kind
            it.affinity = round(float(entry.get("affinity") or 0), 3)
            if kind == "direct":
                s += w["affinity"] * (0.5 + entry["affinity"])
                reasons.append(f"you play {entry['name']}")
            elif kind == "saved":
                s += w.get("saved", 2.0) * (0.5 + entry["affinity"])
                reasons.append(f"{entry['name']} is in your playlists")
            elif kind == "genre":
                # a top act of a genre you play on Last.fm (profile.genre_artists): the scene, beyond the acts you know
                s += float(w.get("genre", 0.8 * w["similar"])) * (0.4 + entry["affinity"])
                via = ", ".join(entry.get("via", [])[:2])
                reasons.append(f"a top {via} act on Last.fm" if via else "a top genre act on Last.fm")
            else:
                s += w["similar"] * (0.4 + entry["affinity"])
                via = ", ".join(entry.get("via", [])[:2])
                reasons.append(f"similar to {via}" if via else "similar artist")
        # the station's whole Last.fm history (history.py): an act it has played gains with its all-time plays. An act
        # it has never played is not marked down here: newcomers are ranked among themselves and hold their own share
        # of the day (newcomers.py), so a vetted act and a new one never compete for the same place
        it.station_plays = None
        if history:
            plays = history.artist_plays(it.artist)
            it.station_plays = plays
            if plays:
                s += float(w.get("history", 0.0)) * history.relevance(plays)
                if plays >= 20:
                    reasons.append(f"{plays:,} plays on the station")
        # Last.fm listeners play it next to the station's own songs (sources/lastfm_similar.py): how strongly, and like what
        if it.fit:
            s += float(w.get("similar_tracks", 0.0)) * min(3.0, it.fit)
            if it.similar_to:
                reasons.append("like " + ", ".join(it.similar_to[:2]))
        if it.from_kept:
            s += float(w.get("kept_release", 0.0))
            reasons.append(f"you kept a song from {it.from_kept}")
        tag_score = 0.0
        hits: list[str] = []
        for t in it.tags:
            tw = tags_w.get(norm(t))
            if tw:
                tag_score += tw
                if tw > 0:
                    hits.append(t)
        if tag_score:
            s += w["tags"] * max(-4.0, min(2.5, tag_score))
        if hits:
            reasons.append("tags: " + ", ".join(hits[:4]))
        if len(it.sources) > 1:
            s += w["source_count"] * (len(it.sources) - 1)
            reasons.append(f"{len(it.sources)} sources")
        if it.editorial:
            s += w["editorial"]
            reasons.append("editorial pick")
        if it.listen_count:
            s += w["listens"] * math.log10(it.listen_count + 1)
        when = it.new_since()       # when it came out; the day a blog or a station had it makes nothing fresh
        if when:
            age = (today - when).days
            s += w["freshness"] * max(0.0, 1.0 - age / fresh_days)
        else:
            s += w["freshness"] * undated
        # what the curator actually kept: sources, blogs, tags and artists with a track record (see learn.py)
        adj, why = adjustment(learned, it.sources, it.tags, it.artist, kind, it.affinity)
        if adj:
            s += float(w.get("learned", 1.0)) * adj
            reasons.extend(why)
        # what the curator has barely seen: a fair look before the keep rate has an opinion (see learn.exploration)
        x = exploration(learned, it.sources, it.tags, it.artist)
        if x:
            s += float(w.get("explore", 1.0)) * x
            if x >= 0.4:
                reasons.append("little history yet")
        # an act the profile does not know, vouched for by more than one place: nothing else lifts a newcomer
        if not entry and (it.editorial or len(it.sources) > 1):
            s += float(w.get("novelty", 0.0))
            if w.get("novelty"):
                reasons.append("new act")
        it.score = round(s, 3)
        it.reasons = reasons
        # The fitted model's word on the card: how likely it is to be kept, from every card you have rated (model.py).
        # For an act the station plays that probability is the rank — ten times it, so the scale reads like the old
        # one and the floor, the repeat penalty and the site's sort keep working. A newcomer keeps the score above:
        # the newcomers are ranked among themselves for their own share of the day, the model has seen few of them,
        # and what vouches for one (its fit) is in that score.
        it.keep_p = None
        if model:
            it.keep_p = model.p(it, today)
            if not newcomers.is_newcomer(it, history):
                it.score = round(10.0 * it.keep_p, 3)
    items.sort(key=lambda i: (-i.score, i.artist_norm))
    log.info("scored %d items; top: %s", len(items), [(i.artist, i.title, i.score) for i in items[:3]])
    return items


def diversify(items: list[Item], cfg: dict) -> list[Item]:
    """One artist must not own the day, nor one tag crawler. Past `max_per_artist` tracks, each further one by the
    same act loses `repeat_penalty` per extra so it drops down the list rather than off it; past
    `max_unknown_per_source` tracks by artists the profile does not know from the same source family (bandcamp,
    rss, musicbrainz…) the same applies, so the day stays anchored on your artists and their associates; and the
    top `shown_rank` is guaranteed `explore_slots` tracks by artists the profile does not know, so newcomers are
    seen. The penalties live in the score itself, which is what the site sorts by, so the order survives the trip."""
    r = cfg.get("ranking") or {}
    per_artist = int(r.get("max_per_artist", 0) or 0)
    per_source = int(r.get("max_unknown_per_source", 0) or 0)
    penalty = float(r.get("repeat_penalty", 2.0))
    slots = int(r.get("explore_slots", 0) or 0)
    shown = int((cfg.get("learn") or {}).get("shown_rank", 80) or 80)
    if not items or not (per_artist or per_source or slots):
        return items
    items.sort(key=lambda i: (-i.score, i.artist_norm))
    a_count: dict[str, int] = {}
    s_count: dict[str, int] = {}
    for it in items:
        extra = 0
        a = it.artist_norm
        if per_artist:
            a_count[a] = a_count.get(a, 0) + 1
            extra = max(extra, a_count[a] - per_artist)
        crowded: str | None = None
        if per_source and not it.match_kind:
            for fam in {s.split(":")[0] for s in it.sources if s}:
                s_count[fam] = s_count.get(fam, 0) + 1
                if s_count[fam] - per_source > extra:
                    extra, crowded = s_count[fam] - per_source, fam
        if extra > 0:
            it.score = round(it.score - penalty * extra, 3)
            it.reasons.append(f"many unknown acts from {crowded} today" if crowded else f"no. {a_count.get(a, 0)} by them today")
    items.sort(key=lambda i: (-i.score, i.artist_norm))
    if slots and len(items) > shown:
        top = items[:shown]
        have = sum(1 for i in top if not i.match_kind)
        need = slots - have
        if need > 0:
            floor = top[-1].score
            for it in [i for i in items[shown:] if not i.match_kind][:need]:
                it.score = round(floor + 0.001, 3)
                it.reasons.append("explore slot")
            items.sort(key=lambda i: (-i.score, i.artist_norm))
    return items
