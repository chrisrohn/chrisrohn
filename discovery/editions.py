"""Which edition of a song a playlist row is: the original, a radio edit, an extended mix, a remix, a live take.

YouTube Music names the same recording many ways ("Song", "Song (Official Video)", "Song - Remastered 2011") and
files genuinely different recordings under near-identical titles ("Song (Radio Edit)", "Song (X Remix)"). The
Cleanup tab needs both told apart: two uploads of the *same* edition are a duplicate to resolve, two editions are
a judgement call. `edition_of` peels the bracketed and dashed suffixes off a title, keeps what they said as a
label, and names the edition the musical content belongs to. The site carries the same rules in
site/src/editions.js for its live playlist scan — keep the two in step.
"""
from __future__ import annotations

import re

from .util import norm

# editions whose release year is their own, not the original song's: a verified year says nothing about them
YEAR_FREE = frozenset({"remix", "live", "acoustic", "instrumental", "demo"})
# the most specific edition wins when a title stacks suffixes ("Song (X Remix) (Radio Edit)" is the remix)
_RANK = {"remix": 7, "live": 6, "acoustic": 5, "instrumental": 4, "demo": 3, "extended": 2, "radio": 1, "original": 0}

# a trailing "(…)", "[…]" or " - …" chunk; the same chunk can sit several deep, so the peel repeats
_TAIL_RE = re.compile(r"\s*(?:[\(\[](?P<br>[^\(\)\[\]]*)[\)\]]|\s[-–—]\s*(?P<dash>[^\(\)\[\]\-–—]{2,60}?))\s*$")
_FEAT_TAIL_RE = re.compile(r"^(?:feat\.?|ft\.?|featuring|with)\s+(?P<who>.+)$", re.I)
# the markers that add nothing musical: the upload's form, the mastering, the edition of the album it sits on
_PLAIN_RE = re.compile(
    r"^(?:official(?:\s+(?:music\s+)?(?:video|audio|visuali[sz]er|lyric\s+video|hd\s+video|version))?|(?:music|lyric|hd|hq|4k|full)\s+video|video|audio|visuali[sz]er|lyrics?|"
    r"hq|hd|4k|explicit|clean|mono|stereo|(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?|remastered\s+version|"
    r"\d+(?:st|nd|rd|th)[\s-]anniversary(?:\s+(?:edition|version|remaster))?|anniversary\s+edition|deluxe(?:\s+(?:edition|version))?|"
    r"expanded(?:\s+edition)?|bonus\s+track(?:\s+version)?|reissue|re-issue|original(?:\s+(?:mix|version))?|album\s+version|single|"
    r"from\s+.{1,60}|taken\s+from\s+.{1,60}|out\s+now.*|new\s+single|premiere|official|prod\.?\s+by\s+.{1,40}|sped\s+up|slowed(?:\s+\+\s+reverb)?)$",
    re.I,
)
_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("live", re.compile(r"^(?:live(?:\s+(?:at|from|in|on|version|session|acoustic|\d{4}).*)?|.*\blive\s+(?:at|from|in|on|session|version)\b.*|.*\bsession\b.*|.*\blive$)$", re.I)),
    ("acoustic", re.compile(r"^(?:acoustic(?:\s+version)?|unplugged|stripped(?:\s+(?:back|down))?|piano\s+version|.*\bacoustic\b.*)$", re.I)),
    ("instrumental", re.compile(r"^(?:instrumental(?:\s+(?:mix|version))?|karaoke(?:\s+version)?|.*\binstrumental$)$", re.I)),
    ("demo", re.compile(r"^(?:demo(?:\s+version)?|.*\bdemo$|rough\s+mix|early\s+version|alternate(?:\s+(?:take|version|mix))?|alt\.?\s+(?:take|version|mix))$", re.I)),
    ("radio", re.compile(r"^(?:radio\s+(?:edit|mix|version)|single\s+(?:edit|version|mix)|(?:short|7\"?|7\s*inch)\s+(?:edit|version|mix)|edit(?:ed)?(?:\s+version)?|album\s+edit|clean\s+edit)$", re.I)),
    ("extended", re.compile(r"^(?:extended(?:\s+(?:mix|version|edit|club(?:\s+mix)?|play))?|(?:12\"?|12\s*inch)\s+(?:mix|version|edit)|club\s+(?:mix|version|edit)|full\s+length(?:\s+version)?|long\s+version|original\s+extended(?:\s+mix)?|dub(?:\s+(?:mix|version))?)$", re.I)),
    # "<who> Remix", "<who>'s Dub", "<who> Version", "Remix by <who>" — a named other hand on the recording
    ("remix", re.compile(r"^(?:(?P<who>.+?)\s+(?:remix|rmx|rework|re-work|re-edit|reedit|edit|dub|bootleg|flip|refix|rerub|version|mix|remake|vip|cover|revisions?|re-?write|rub|re-?recording|reprise|interpretation|reinterpretation|remodel|reconstruction|dubplate|treatment|take|re-?imagined|re-?imagining|re-?interpreted|reconstructed|mash-?up|re-?touch|re-?werk|redux|redo|extended(?:\s+(?:mix|remix|edit|play))?)|remix(?:\s+by\s+(?P<by>.+))?|remixed\s+by\s+.+|(?P<who2>.+?)\s+remix\b.*|mix\s+by\s+(?P<by2>.+))$", re.I)),
]
_YEAR_ONLY_RE = re.compile(r"^(?:19|20)\d\d$")


def _label(text: str) -> str:
    """The suffix as the tab shows it: case tidied, the noise trimmed."""
    t = re.sub(r"\s+", " ", text).strip(" -–—")
    return t if t.isupper() and len(t) <= 4 else " ".join(w if (w.isupper() and len(w) > 1) or w[:1].isdigit() else w[:1].upper() + w[1:] for w in t.split(" "))


def edition_of(title: str | None) -> dict:
    """{"core": the song title without any suffix, "edition": original|radio|extended|remix|live|acoustic|instrumental|demo|other,
    "label": what the suffixes said ("Official Video", "Fred Falke Remix · Radio Edit"), "featuring": [names]}

    A bracketed note that names no edition ("(The Vampire Song)", "(WWW)") is a subtitle: it stays in the label so the
    tab shows it, and the row still counts as the original."""
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    labels: list[str] = []
    matched: list[str] = []      # the chunks that named an edition: what tells one remix (or live take) from another
    featuring: list[str] = []
    edition = "original"
    for _ in range(5):
        m = _TAIL_RE.search(t)
        if not m or m.start() == 0:
            break
        chunk = (m.group("br") if m.group("br") is not None else m.group("dash") or "").strip()
        if not chunk:
            t = t[: m.start()].rstrip()
            continue
        f = _FEAT_TAIL_RE.match(chunk)
        if f:
            featuring[0:0] = [x.strip() for x in re.split(r"\s*(?:,|&|\band\b)\s*", f.group("who")) if x.strip()]
            t = t[: m.start()].rstrip()
            continue
        if _YEAR_ONLY_RE.match(chunk) or _PLAIN_RE.match(chunk):
            labels.insert(0, _label(chunk))
            t = t[: m.start()].rstrip()
            continue
        kind = next((name for name, rx in _RULES if rx.match(chunk)), None)
        if kind is None and m.group("br") is None:
            break   # a dashed tail that names no edition is part of the title ("Song - Part 2")
        # a bracketed note that names no edition is a subtitle ("Bloodletting (The Vampire Song)"): shown, not judged
        if kind is not None and _RANK[kind] > _RANK[edition]:
            edition = kind
        if kind is not None:
            matched.insert(0, chunk)
        labels.insert(0, _label(chunk))
        t = t[: m.start()].rstrip()
    # a featured credit that sits inside the title with no bracket
    m = re.search(r"\s+(?:feat\.?|ft\.?|featuring)\s+(?P<who>.+)$", t, re.I)
    if m:
        featuring[0:0] = [x.strip() for x in re.split(r"\s*(?:,|&|\band\b)\s*", m.group("who")) if x.strip()]
        t = t[: m.start()].rstrip()
    return {"core": t.strip(" -–—") or str(title or "").strip(), "edition": edition, "label": " · ".join(labels), "featuring": featuring,
            "variant": _variant(edition, matched), "form": _form(matched), "take": " · ".join(_label(m) for m in matched)}


# words that say how long a take is, not whose it is: "X Remix", "X Extended Mix" and "X Remix (Radio Edit)" are one remix
_FORM_WORDS = re.compile(r"\b(?:radio\s+(?:edit|mix|version)|single\s+(?:edit|version|mix)|short\s+(?:edit|version)|album\s+edit|clean\s+edit|"
                         r"extended(?:\s+(?:mix|version|edit|club(?:\s+mix)?|play|remix))?|club\s+(?:mix|version|edit)|full\s+length(?:\s+version)?|"
                         r"long\s+version|12\s*(?:inch)?\s+(?:mix|version)|remix(?:ed)?|rmx|mix|version)\b", re.I)
_RADIO_FORM = re.compile(r"\b(?:radio\s+(?:edit|mix|version)|single\s+(?:edit|version|mix)|short\s+(?:edit|version)|(?:7\s*(?:inch|\")?\s+(?:edit|version|mix))|album\s+edit|clean\s+edit)\b|^edit(?:ed)?(?:\s+version)?$", re.I)
_EXTENDED_FORM = re.compile(r"\b(?:extended|club\s+(?:mix|version|edit)|full\s+length|long\s+version|12\s*(?:inch|\")?\s+(?:mix|version|edit))\b|^dub(?:\s+(?:mix|version))?$", re.I)
# within one variation the regular take stays, then the extended one, the radio edit only when it is all there is
FORM_RANK = {"regular": 0, "extended": 1, "radio": 2}


def _form(matched: list[str]) -> str:
    if any(_RADIO_FORM.search(m) for m in matched):
        return "radio"
    if any(_EXTENDED_FORM.search(m) for m in matched):
        return "extended"
    return "regular"


def _variant(edition: str, matched: list[str]) -> str:
    """Which take of the song a row is, as a key: the copies of one variation are kept to one.

    An unremixed song is one variation whatever its length: the original, its radio edit and its extended mix are
    the same take, and the regular one is kept (form_of: the extended mix next, the radio edit only when it is the
    only one). A remix, a live take, an acoustic or instrumental version, a demo is told apart by whose it is ("remix:
    fred falke" is not "remix:villa"), its length words dropped ("X Remix", "X Extended Mix" and "X Remix (Radio
    Edit)" are one remix). Anything finer is kept apart: splitting too coarsely would delete a remix."""
    if edition in ("original", "radio", "extended"):
        return "original"
    text = " ".join(norm(m) for m in matched)
    words = " ".join(_FORM_WORDS.sub(" ", text).split()) if edition == "remix" else text.strip()
    return f"{edition}:{words}" if words else edition


def variation_of(title: str | None) -> str:
    """The variation key of a playlist row's title (see _variant)."""
    return edition_of(title)["variant"]


def form_of(title: str | None) -> str:
    """How long a take this row is within its variation: "regular", "extended" or "radio" (see FORM_RANK)."""
    return edition_of(title)["form"]


# editions a release year is shared with: the radio edit and the extended mix come out with the original single
YEAR_FAMILY = frozenset({"original", "radio", "extended"})


def _compact(s: str | None) -> str:
    """norm() with the spaces gone too: "Let's Go Surfing" = "Lets Go Surfing", "Red Light" = "Redlight", "N.A.S.A." = "NASA"."""
    return "".join(norm(s).split())


def same_recording(candidate: str | None, ours: str | None) -> bool:
    """Whether a catalogue's title names the same recording as ours: the same song (core title) and the same take.

    The original, its radio edit and its extended mix are one release for dating purposes; a remix, a live take or an
    acoustic version is its own recording and only matches the same one ("Song (Fred Falke Remix)" never matches
    "Song", and "Song" never matches "Song (Live at X)"). This replaced a prefix match that let a remix borrow the
    original's year."""
    c, o = edition_of(candidate), edition_of(ours)
    if not _compact(c["core"]) or _compact(c["core"]) != _compact(o["core"]):
        return False
    return c["variant"] == o["variant"]


EDITIONS = ("original", "radio", "extended", "remix", "live", "acoustic", "instrumental", "demo")


# the separators a credit really uses (never "and", "with" or "x": "Belle and Sebastian" stays whole)
_CREDIT_SPLIT = re.compile(r"\s*(?:,|&|\+|/|\bvs\.?(?=\s))\s*", re.I)


def primary_artist(artist: str | None) -> str:
    """The first credited act, as a key: "Aili & Orson" = "Aili", "Glen Check (글렌체크)" = "Glen Check",
    "Julian Sanza Feat.Future Feelings" = "Julian Sanza"."""
    a = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]\s*", " ", str(artist or ""))
    a = re.sub(r"\s+(?:feat|ft)(?:\.\s*|\s+).+$|\s+featuring\s+.+$", "", a, flags=re.I).strip()
    first = next((p for p in _CREDIT_SPLIT.split(a) if p.strip()), a)
    return "".join(norm(first).split()) or "".join(norm(artist).split())


def song_key(artist: str | None, title: str | None) -> tuple[str, str]:
    """The (artist, core title) pair that makes two playlist rows the same song, whatever their edition: the first
    credited act (a duet's second name, a bracketed native spelling and a "feat." credit do not split a song) and the
    core title with spaces and punctuation gone (2026-11-28: 34 songs were held twice under two spellings)."""
    return primary_artist(artist), _compact(edition_of(title)["core"])
