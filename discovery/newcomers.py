"""The day's share of new artists: acts the station has never played, chosen for how well they fit its sound.

An act the station has played is vetted, so it is kept far more often (26–37% against a few percent) — but a feed of
only those would never find anyone new, and finding new acts is half the point. So the day is two lists: the
established acts (played on the station, or in your profile or playlists), ranked as ever, and the newcomers, ranked
among themselves, which hold `share` of every stretch of release dates in it (recency.py; more when the established
acts run short there).

A newcomer must fit the format to be in the share at all: Last.fm listeners play it next to the station's own songs
(sources/lastfm_similar.py: `fit`, `similar_to`), it is Last.fm-similar to an act you play or a top act of your
genres (profile kinds "similar" / "genre"), or its genre tags score at least `min_tag_score` in your tag profile.
A newcomer with none of that — a blog headline, a radio spin, a tag crawl's stray — is not shown."""
from __future__ import annotations

from .models import Item
from .util import norm


def is_newcomer(it: Item, history) -> bool:
    """An act the station has never played and that your profile does not count as yours (played under another
    name, or in your playlists). Without a history snapshot nobody is a newcomer: there is no evidence to judge by."""
    return bool(history) and not it.station_plays and it.match_kind not in ("direct", "saved")


def fit_evidence(it: Item, profile: dict, ncfg: dict) -> str | None:
    """Why a newcomer fits the station's sound, or None when nothing says it does."""
    if it.fit > 0 and it.similar_to:
        return "like " + ", ".join(it.similar_to[:2])
    if it.from_kept:
        return "you kept another song from it"
    if it.match_kind in ("similar", "genre") and it.matched_artist:
        return "similar to your artists" if it.match_kind == "similar" else "a top act of your genres"
    tags = profile.get("tags") or {}
    score = sum(float(tags.get(norm(t), 0) or 0) for t in it.tags)
    if score >= float(ncfg.get("min_tag_score", 0.3)):
        return "your genres: " + ", ".join(t for t in it.tags if float(tags.get(norm(t), 0) or 0) > 0)[:60]
    return None


def lookup_order(est: list[Item], new: list[Item], share: float) -> list[Item]:
    """The order the resolver takes the candidates in: each list in its own order, a newcomer after every few vetted
    candidates so they get about `share` of the YouTube lookups. Resolution stops when its time is up; in score order
    the newcomers, which score lower, were the ones left unresolved."""
    if not new or not est:
        return est + new
    share = min(0.9, max(0.05, share))
    out: list[Item] = []
    ei = ni = 0
    while ei < len(est) or ni < len(new):
        if ni < len(new) and (ei >= len(est) or ni < (len(out) + 1) * share):
            out.append(new[ni])
            ni += 1
        else:
            out.append(est[ei])
            ei += 1
    return out
