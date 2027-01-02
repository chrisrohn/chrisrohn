"""Is it that act? Names are shared, and a page found by name alone is often somebody else's.

Measured on Deezer on 2027-01-02, 260 acts the station plays: 4% were watched on another act's page, AIR, Kavinsky,
Mason and DARE among them, so their releases were missed and strangers' offered instead. The station knows better than
a name: it knows songs. Whoever made the song it plays by "AIR" is the AIR it means, so the watches look an act up by
one of its own songs (sources/deezer.py, sources/ytmusic_artists.py) and fall back on the name only for an act with no
songs to go by.

A right page can still hold strangers, because the stores file several acts of one name together. Two signs give those
releases away (`strangers`): a title in a script none of the act's songs use (a Cyrillic single by a Swedish band), and
a flood, more releases in a month than an act makes (the sleep-music page "Frequency": one a day)."""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from datetime import date

from . import util
from .history import HISTORY_FILE
from .models import Item
from .util import log, norm, read_json

ASK = 4                 # of an act's songs, how many are looked for before giving up
ENOUGH = 3              # with this many looked for and none found, the act is not there: a page of its name is another's
FLOOD_DAYS = 30
FLOOD = 5               # releases in FLOOD_DAYS from which a page is not one act's
_SCRIPTS = ("CYRILLIC", "HANGUL", "HIRAGANA", "KATAKANA", "CJK", "ARABIC", "HEBREW", "THAI", "DEVANAGARI", "GEORGIAN", "ARMENIAN")


class KnownSongs:
    """The songs the station knows each act by: its play history, the most played first, then the year playlists."""

    def __init__(self, rows: list | None = None, entries: list | None = None):
        plays: dict[str, dict[str, int]] = defaultdict(dict)
        for r in rows or []:
            if isinstance(r, (list, tuple)) and len(r) >= 3 and r[0] and r[1]:
                plays[norm(str(r[0]))].setdefault(str(r[1]), int(r[2] or 0))
        for e in entries or []:
            if e.get("artist") and e.get("title"):
                plays[norm(str(e["artist"]).removesuffix(" - Topic"))].setdefault(str(e["title"]), 0)
        self.songs = {n: sorted(t, key=lambda x: (-t[x], x)) for n, t in plays.items() if n}

    @classmethod
    def load(cls, profile: dict) -> KnownSongs:
        data = read_json(util.DATA_DIR / HISTORY_FILE, {}) or {}
        return cls(data.get("rows") if isinstance(data, dict) else None, (profile.get("youtube") or {}).get("entries"))

    def of(self, name: str | None) -> list[str]:
        return self.songs.get(norm(name), [])


def scripts(text: str | None) -> set[str]:
    """The non-Latin scripts a text uses."""
    names = (unicodedata.name(c, "") for c in str(text or "") if c.isalpha() and ord(c) > 0x24F)
    return {s for n in names for s in _SCRIPTS if n.startswith(s)}


def strangers(items: list[Item], known: KnownSongs, today: date | None = None) -> list[Item]:
    """The items without those that another act of the same name made."""
    today = today or date.today()
    recent: dict[str, set[str]] = defaultdict(set)
    fresh = lambda i: i.kind == "release" and i.release_date and i.date_kind == "release" and 0 <= (today - i.release_date).days <= FLOOD_DAYS   # noqa: E731
    for it in items:
        if fresh(it):
            recent[it.artist_norm].add(norm(it.release or it.title))
    out, script, flood = [], 0, 0
    for it in items:
        songs = known.of(it.artist)
        if songs and scripts(it.title) - set().union(scripts(it.artist), *(scripts(s) for s in songs)):
            script += 1
        elif fresh(it) and len(recent[it.artist_norm]) >= FLOOD:
            flood += 1
        else:
            out.append(it)
    if script or flood:
        log.info("identity: %d releases by other acts of the same name left out (%d in a script the act never used, %d from a page with %d or more releases in %d days)",
                 script + flood, script, flood, FLOOD, FLOOD_DAYS)
    return out
