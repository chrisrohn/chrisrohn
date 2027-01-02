"""The clean-up's judge: may this song move to another year, on everything anybody knows about it?

The nightly job used to move a song on one recording-level fact from one catalogue. Audited on 2027-01-02, its 506
moves included modern remixes filed at their original's year (Télépopmusik "Breathe (Digitalism Remix)", 2021 → 2002)
because MusicBrainz said so, while Deezer, the recording's own ISRC and the station's first play all said 2021.

Every witness is weighed here, each for what it can prove:
  * the catalogues (MusicBrainz, Discogs, Deezer, Apple Music, and the label's "Released on" date on YouTube's audio
    track) say when a release holding this very take came out. They are late when they only know a reissue, and early
    when they hand a remix its original's date, so the earliest year counts only when something else bears it out;
  * the ISRC is assigned before the release: a take is not older than its code, unless the station played it before. It
    comes with Deezer's match, so it backs the other catalogues, not Deezer by itself;
  * the scrobble log and the day the row was added: a take is not younger than its first play;
  * the curator's own filing is the answer until the evidence beats it. Nothing moves on a doubt; a doubt is looked up
    again on a later night, and never becomes a question.

A move needs a year two witnesses name and none contradicts. Later than the curator filed it, only a remix or version
by a named hand can go (that is what a remix filed at its original's year looks like): for the original song, a later
year is where a catalogue that missed the first release puts it."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .util import norm

FAMILIES = {"musicbrainz": "MusicBrainz", "discogs": "Discogs", "deezer": "Deezer", "itunes": "Apple Music", "label": "the label's date on YouTube"}
CODED = 2005          # from here on an ISRC is assigned with the release; older recordings were given theirs when they were digitised
# words that say what a version is for, not whose it is: "US Club Mix", "7-Inch Version", "Original Radio Edit"
_FORMAT = re.compile(r"\b(?:\d+(?:\s*(?:inch|in|st|nd|rd|th))?|inch|vinyl|cd|original|radio|single|album|us|uk|usa|european|club|dance|disco|maxi|main|full|long|short|extended|special|bonus|"
                     r"alternate|alternative|early|first|second|new|old|standard|master(?:ed)?|remaster(?:ed)?|anniversary|mono|stereo|instrumental|vocal|acappella|a\s*cappella|demo|live|"
                     r"session|edit(?:ed)?|mix(?:ed)?|remix(?:ed)?|version|dub|cut|take|rework|re\s*edit|reprise|cover|the|a|by|and|of|x|feat)\b")


def named_hand(variant: str) -> bool:
    """Is this take somebody's ("remix:digitalism"), or only a format of the song ("remix:us club", "remix:7 inch")?"""
    kind, _, who = str(variant or "").partition(":")
    return kind == "remix" and bool(_FORMAT.sub(" ", norm(who)).strip())


@dataclass
class Judgement:
    year: int | None = None                       # where the take belongs, when it is sure
    why: str = ""                                 # the witnesses, in words, or what is in the way
    witnesses: list[str] = field(default_factory=list)

    @property
    def sure(self) -> bool:
        return self.year is not None


def catalogue_years(found: dict[str, int] | None, label: int | None = None) -> dict[str, int]:
    """One year a family: three MusicBrainz lookups are one catalogue."""
    out: dict[str, int] = {}
    for src, y in (found or {}).items():
        fam = "musicbrainz" if src.startswith("musicbrainz") else src
        if fam in FAMILIES and y:
            out[fam] = min(int(y), out.get(fam, int(y)))
    if label:
        out["label"] = int(label)
    return out


def judge(found: dict[str, int] | None, *, filed: int, variant: str = "original", reissue: bool = False, played: date | None = None, added: date | None = None,
          label: int | None = None) -> Judgement:
    """Where a take belongs. `filed` is the year the curator filed it in; `reissue`: its title says remaster or reissue."""
    own, named = variant.partition(":")[0] != "original", named_hand(variant)
    years = catalogue_years(found, label)
    isrc = int((found or {}).get("isrc") or 0) or None
    last = min((d.year for d in (played, added) if d), default=date.today().year)
    late = {f: y for f, y in years.items() if y > last}
    years = {f: y for f, y in years.items() if y <= last}
    if not years:
        return Judgement(why=f"every date found is later than {last}, when it was already here" if late else "no catalogue dates it")
    coded = isrc if isrc and CODED <= isrc <= last else None        # a code assigned after the first play says nothing

    def backing(y: int, without: str = "") -> list[str]:
        out = [FAMILIES[f] for f, v in years.items() if v == y and f != without]
        if isrc == y:
            out.append("its ISRC")
        if played and played.year == y:
            out.append("the station's first play")
        return out

    first = min(years.values())
    lone = [f for f, y in years.items() if y == first]
    if own and coded and first < coded and len(lone) == 1:
        # one catalogue dates a take to before its own code was assigned: on a remix, that is the original's date. It is
        # set aside when the others agree on a later year, but not against a curator who filed it there with a
        # catalogue of record
        rest = {f: y for f, y in years.items() if f != lone[0] and y >= coded}
        nxt = min(rest.values(), default=None)
        stands = first == filed and lone[0] in ("musicbrainz", "discogs")
        if nxt and len(backing(nxt, lone[0])) + (coded == nxt - 1) >= 2 and not stands:
            years, first = rest, nxt
        else:
            return Judgement(why=f"{FAMILIES[lone[0]]} says {first}, before its ISRC was assigned ({coded})")
    elif coded and first < coded and len(lone) == 1:
        return Judgement(why=f"{' and '.join(FAMILIES[f] for f in lone)} say{'s' if len(lone) == 1 else ''} {first}, before its ISRC was assigned ({coded})")
    who = backing(first)
    cats = [f for f, y in years.items() if y == first]
    # the code usually comes with Deezer's match, so those two are one witness: a namesake's song brings its own code
    sure = len(cats) >= 2 or len(who) >= (3 if cats == ["deezer"] and isrc == first and first != filed else 2)
    if not own and not sure and cats[0] in ("musicbrainz", "discogs") and isrc == first - 1:
        sure = True                 # coded at the end of one year, out the next
        who.append("its ISRC (the year before)")
    if own and first < filed and len(cats) == 1 and sure and any(y > first for y in years.values()) and not (played and played.year <= first):
        sure = False                # one catalogue and a code from the year before it came out: the date may be the original's
    if not sure:
        return Judgement(why=f"only {who[0]} says {first}")
    if first > filed:
        if not own:
            return Judgement(why=f"{' and '.join(who)} say {first}, later than it was filed: the first release may be missing there")
        if not named or reissue:
            return Judgement(why=f"{' and '.join(who)} say {first}: the date of a new edition, not of a new version")
    return Judgement(first, f"{', '.join(who[:-1])} and {who[-1]}" if len(who) > 1 else who[0], who)
