"""The judge of the nightly clean-up (discovery/evidence.py) on the cases it was written for, and the guards around what
the job takes out and puts in."""
from __future__ import annotations

from datetime import date

import pytest

from discovery import cleanup, evidence, util
from discovery import years as Y
from discovery.cleanup import History, acts_of, credits_of, same_act
from discovery.evidence import judge, named_hand
from discovery.util import item_key, read_json, write_json
from tests.test_cleanup import FakeYT, _cfg, box, facts, row  # noqa: F401

P = date


@pytest.mark.parametrize(("what", "found", "kw", "year"), [
    # what a past night did: a modern remix filed at its original's year, on one catalogue's word
    ("Télépopmusik, Breathe (Digitalism Remix)", {"musicbrainz": 2002, "deezer": 2021, "isrc": 2021}, {"filed": 2021, "variant": "remix:digitalism", "played": P(2021, 8, 1)}, 2021),
    ("Scandroid, Shout (The Forgotten Remix)", {"musicbrainz": 2017, "deezer": 2022, "isrc": 2022}, {"filed": 2022, "variant": "remix:forgotten", "played": P(2022, 5, 1)}, 2022),
    ("Yelle, Ce jeu (Tepr Remix)", {"musicbrainz": 2007, "deezer": 2008, "isrc": 2008}, {"filed": 2008, "variant": "remix:tepr"}, 2008),
    # filed by the curator at the original's year
    ("We Are The People (Adam Sellouk Remix)", {"musicbrainz": 2024, "deezer": 2025, "isrc": 2024}, {"filed": 2010, "variant": "remix:adam sellouk"}, 2024),
    ("Look Right Through (MK Vocal Edit): a store gives it the original's date", {"musicbrainz": 2013, "itunes": 2010, "deezer": 2013, "isrc": 2012}, {"filed": 2010, "variant": "remix:mk vocal"}, 2013),
    ("Falling (Phantoms Remix), out the January after it was coded", {"itunes": 2021, "deezer": 2021, "isrc": 2020}, {"filed": 2020, "variant": "remix:phantoms"}, 2021),
    # right as filed, whatever one catalogue says
    ("Hard To Love (Douze Remix)", {"musicbrainz": 2026, "deezer": 2025, "isrc": 2025}, {"filed": 2025, "variant": "remix:douze", "played": P(2025, 11, 27)}, 2025),
    ("The Boxer (DFA Mix Edit)", {"musicbrainz-search": 2019, "itunes": 2005, "deezer": 2019, "isrc": 2005}, {"filed": 2005, "variant": "remix:dfa", "played": P(2025, 11, 25)}, 2005),
    # not somebody's version: a new edition of the song, whose date is the edition's
    ("Smalltown Boy (US Club Mix)", {"itunes": 2026, "deezer": 2026, "isrc": 2024}, {"filed": 1984, "variant": "remix:us club"}, None),
    ("Disco Dancer (7-Inch Version) [2023 Remaster]", {"musicbrainz": 2023, "deezer": 2023, "isrc": 2023}, {"filed": 1988, "variant": "remix:7 inch", "reissue": True}, None),
    ("a remaster of a named remix", {"musicbrainz": 2023, "deezer": 2023, "isrc": 2023}, {"filed": 1988, "variant": "remix:francois k", "reissue": True}, None),
    # the original song: earlier on two witnesses, never later, never on one
    ("Never Say Never, coded the year before", {"musicbrainz": 1982, "deezer": 1992, "isrc": 1981}, {"filed": 1992}, 1982),
    ("Ready For The Floor", {"musicbrainz": 2007, "deezer": 2008, "isrc": 2007}, {"filed": 2008}, 2007),
    ("one catalogue alone", {"musicbrainz": 2002, "deezer": 2004}, {"filed": 2004}, None),
    ("before its own code", {"musicbrainz": 2007, "deezer": 2008, "isrc": 2008}, {"filed": 2008}, None),
    ("two catalogues before a code assigned for a reissue", {"musicbrainz": 2010, "deezer": 2010, "isrc": 2012}, {"filed": 2016}, 2010),
    ("later than filed", {"musicbrainz": 2011, "discogs": 2011, "deezer": 2011}, {"filed": 2010}, None),
    # Deezer and the code that comes with its match are one witness: a namesake's song brings both
    ("They Don't Know, another act's", {"musicbrainz": 2014, "deezer": 2005, "isrc": 2005}, {"filed": 2015, "played": P(2014, 9, 1)}, None),
    # the scrobble log and the playlist outrank everybody
    ("played before every date", {"musicbrainz": 2026, "deezer": 2026, "isrc": 2026}, {"filed": 2014, "variant": "remix:x", "played": P(2014, 1, 1)}, None),
    ("added before every date", {"musicbrainz": 2026, "deezer": 2026}, {"filed": 2020, "variant": "remix:x", "added": P(2021, 1, 1)}, None),
    ("nobody knows", {}, {"filed": 2020}, None),
])
def test_the_judge(what, found, kw, year):
    got = judge(found, **kw)
    assert got.year == year, f"{what}: {got}"
    assert got.why


def test_the_labels_date_is_a_witness_and_named_hands_are_told_from_formats():
    assert judge({"musicbrainz": 2005}, filed=2007, label=2005).year == 2005 and judge({"musicbrainz": 2005}, filed=2007, label=2016).year is None
    for v in ("remix:us club", "remix:7 inch", "remix:original radio", "remix:2021 single", "remix:extended dance", "remix", "original", "live:at x"):
        assert not named_hand(v), v
    for v in ("remix:digitalism", "remix:mk vocal", "remix:dark", "remix:cafe del mar", "remix:rac"):
        assert named_hand(v), v


# ---------- who made an upload ----------

def _desc(title, *acts, released="2019-05-10"):
    return f"Provided to YouTube by Label\n\n{' · '.join([title, *acts])}\n\nAlbum\n\n℗ 2019 Label\n\nReleased on: {released}\n\nAuto-generated by YouTube."


def test_an_audio_track_says_who_made_it_and_when_it_came_out():
    assert credits_of(_desc("Synth on Fire", "DRYVE", "Guest")) == (["DRYVE", "Guest"], 2019)
    assert credits_of("my holiday · in spain\nReleased on: 2019-05-10") == ([], None)               # anybody's words, not YouTube's
    f = cleanup.facts_of({"snippet": {"title": "Synth on Fire", "channelTitle": "Release - Topic", "description": _desc("Synth on Fire", "DRYVE")}}, "US")
    assert f["acts"] == ["DRYVE"] and f["label"] == 2019 and acts_of("Release", f) == {"dryve"}


def test_the_same_title_by_somebody_else_is_no_replacement():
    topic = lambda who, **kw: facts("Candyfloss", f"{who} - Topic", **kw)  # noqa: E731
    assert not same_act(acts_of("Kali", None), topic("Superfan")) and not same_act(acts_of("Release", None), topic("Wilco"))      # nobody known: no
    assert same_act(acts_of("Djedotronic", None), topic("Djedjotronic")) and same_act(acts_of("Bubs", None), topic("LEFTI", acts=["LEFTI", "Bubs"]))
    assert same_act(acts_of("!!!", None), topic("!!!")) and not same_act(acts_of("!!!", None), topic("???"))
    assert same_act(acts_of("Flevans", None), facts("Flevans - Searching For (Official Video)", "Some Label")) and not same_act(acts_of("Flevans", None), facts("Searching For", "Some Label"))


def _fresh(**found):
    return {"v": Y.CACHE_VERSION, "m": Y.MATCH_VERSION, "dates": {}, "found": found}


def test_a_wrong_replacement_is_taken_back_and_the_right_one_is_left(box):  # noqa: F811
    pl = {"PL19": [], "PL20": [row("i1", "wilco", "Candyfloss", "Wilco - Topic"), row("i2", "good", "The End", "Djedjotronic - Topic"), row("i3", "alias", "Dreamhunt", "Shinichi Osawa - Topic")], "PL21": []}
    f = {"wilco": facts("Candyfloss", "Wilco - Topic", 178), "good": facts("The End", "Djedjotronic - Topic"), "alias": facts("Dreamhunt", "Shinichi Osawa - Topic", 301),
         "mine": facts("Candy Floss", "Release - Topic", 190, blocked=True, acts=["Cotton Club"]), "old": facts("The End", "Djedotronic - Topic", blocked=True), "was": facts("Dreamhunt", "MONDO GROSSO - Topic", 301, blocked=True)}
    at = "2026-12-04T10:00:00+00:00"
    def swap(key, artist, old, new): return [{"at": at, "op": "insert", "playlistId": "PL20", "year": "2020", "videoId": new, "key": key, "artist": artist, "title": "t", "take": "original", "cat": "streamable", "why": "x"},
                                             {"at": at, "op": "delete", "playlistId": "PL20", "year": "2020", "videoId": old, "key": key, "artist": artist, "title": "t", "take": "original", "cat": "streamable", "why": "x"}]
    write_json(cleanup.LEDGER_PATH, [*swap("a", "Release", "mine", "wilco"), *swap("b", "Djedotronic", "old", "good"), *swap("c", "MONDO GROSSO", "was", "alias")])
    write_json(Y.YEAR_CACHE, {})
    yt = FakeYT(pl, f)
    report = cleanup.run(_cfg(), yt=yt)
    assert [r["videoId"] for r in yt.pl["PL20"]] == ["mine", "good", "alias"] and report["done"] == {"undo": 1}          # the same recording under another name stays
    assert cleanup.run(_cfg(), yt=yt, force=True)["done"] == {}


def test_a_remix_a_past_night_misfiled_goes_back_to_its_own_year(box, monkeypatch):  # noqa: F811
    title = "Shout (Forgotten Remix)"
    pl = {"PL19": [row("i1", "s1", title, "Scandroid - Topic", added="2026-12-02T00:00:00Z")], "PL20": [], "PL21": []}
    key = item_key("Scandroid", "Shout")
    write_json(cleanup.LEDGER_PATH, [{"at": "2026-12-02T10:00:00+00:00", "op": o, "playlistId": p, "year": y, "videoId": "s1", "key": key, "artist": "Scandroid", "title": "Shout", "take": "remix:forgotten", "cat": "moves", "why": "x"}
                                     for o, p, y in (("insert", "PL19", "2019"), ("delete", "PL21", "2021"))])
    write_json(Y.YEAR_CACHE, {item_key("Scandroid", title): _fresh(musicbrainz=2019, deezer=2021, isrc=2021)})
    yt = FakeYT(pl, {"s1": facts(title, "Scandroid - Topic")})
    cleanup.run(_cfg(), yt=yt)
    assert [r["videoId"] for r in yt.pl["PL21"]] == ["s1"] and yt.pl["PL19"] == []


def test_a_mark_holds_until_the_curator_retires_it(box):  # noqa: F811
    title, key = "Awake (Com Truise Remix)", item_key("Tycho", "Awake")
    pl = {"PL19": [row("i1", "a", "Awake", "Tycho - Topic"), row("i2", "r", title, "Tycho - Topic", added="2022-01-01T00:00:00Z")], "PL20": [], "PL21": []}
    f = {"a": facts("Awake", "Tycho - Topic"), "r": facts(title, "Tycho - Topic")}
    write_json(Y.YEAR_CACHE, {item_key("Tycho", title): _fresh(musicbrainz=2021, deezer=2021, isrc=2021), key: _fresh(musicbrainz=2018, deezer=2018)})
    write_json(cleanup.RATINGS_PATH, {"cleanup": {"holds": [f"{key}|yearok"]}})
    yt = FakeYT(pl, f)
    cleanup.run(_cfg(), yt=yt)
    assert not yt.log
    write_json(cleanup.RETIRED_PATH, {"marks": [f"{key}|yearok"]})
    cleanup.run(_cfg(), yt=yt, force=True)
    assert [r["videoId"] for r in yt.pl["PL21"]] == ["r"] and [r["videoId"] for r in yt.pl["PL19"]] == ["a"]          # judged on the evidence again
    write_json(cleanup.RATINGS_PATH, {"cleanup": {"holds": [f"{key}|yearok", f"{key}|keep"]}})
    assert cleanup.load_holds() == {f"{key}|keep"}                                                                    # a mark made since counts


def test_what_the_curator_put_back_is_theirs(box):  # noqa: F811
    ledger = [{"at": "2026-12-02T10:00:00+00:00", "op": "delete", "playlistId": "PL20", "videoId": "r2", "year": "2020", "cat": "dupes", "key": "k"}]
    past = History.of(ledger)
    mk = lambda added: cleanup.Copy("2020", "PL20", "r2", "i", 0, "A", "T", added=added)  # noqa: E731
    assert past.put_back(mk("2026-12-05T00:00:00Z")) and not past.put_back(mk("2020-01-01T00:00:00Z"))
    pl = {"PL19": [], "PL20": [row("i1", "r1", "T", "A - Topic"), row("i2", "r2", "T (Radio Edit)", "A - Topic", added="2026-12-05T00:00:00Z")], "PL21": []}
    write_json(cleanup.LEDGER_PATH, ledger); write_json(Y.YEAR_CACHE, {})
    yt = FakeYT(pl, {"r1": facts("T", "A - Topic"), "r2": facts("T (Radio Edit)", "A - Topic")})
    report = cleanup.run(_cfg(), yt=yt)
    assert not yt.log and report["waiting"] == {"put back by you: left alone": 1}


def test_nothing_goes_while_the_year_is_unknown_or_the_lengths_differ(box):  # noqa: F811
    # a better upload in another year: removing the other would take the only hint of the right year with it
    pl = {"PL19": [row("i1", "v1", "Act - Song (Official Video)", "Act")], "PL20": [], "PL21": [row("i2", "a1", "Song", "Act - Topic"), row("i3", "b1", "Long", "Act - Topic"), row("i4", "b2", "Long", "Act - Topic")]}
    f = {"v1": facts("Act - Song (Official Video)", "Act"), "a1": facts("Song", "Act - Topic"), "b1": facts("Long", "Act - Topic", 130), "b2": facts("Long", "Act - Topic", 380)}
    write_json(Y.YEAR_CACHE, {})
    yt = FakeYT(pl, f)
    report = cleanup.run(_cfg(), yt=yt)
    assert not yt.log and report["waiting"] == {"copies in two years, kept until the year is verified": 1, "copies of very different lengths: both kept": 1}
    write_json(Y.YEAR_CACHE, {item_key("Act", "Song"): _fresh(musicbrainz=2019, deezer=2019)})
    cleanup.run(_cfg(), yt=yt, force=True)
    assert [r["videoId"] for r in yt.pl["PL19"]] == ["a1"]                                  # once it is known: the audio track, in its year


def test_rows_that_name_nobody_are_never_one_song(box):  # noqa: F811
    pl = {"PL19": [], "PL20": [row("i1", "x1", "Deleted video", ""), row("i2", "x2", "Deleted video", ""), row("i3", "x3", "Intro", "Release - Topic"), row("i4", "x4", "Intro", "Release - Topic")], "PL21": []}
    write_json(Y.YEAR_CACHE, {})
    yt = FakeYT(pl, {"x3": facts("Intro", "Release - Topic", acts=["One"]), "x4": facts("Intro", "Release - Topic")})
    cleanup.run(_cfg(), yt=yt)
    assert not yt.log


def test_the_copy_that_stays_has_to_be_there_and_a_lost_addition_is_made_again(box):  # noqa: F811
    pl = {"PL19": [], "PL20": [row("i1", "r1", "T", "A - Topic"), row("i2", "r2", "T (Radio Edit)", "A - Topic")], "PL21": []}
    f = {"r1": facts("T", "A - Topic"), "r2": facts("T (Radio Edit)", "A - Topic")}
    write_json(Y.YEAR_CACHE, {})

    class Gone(FakeYT):
        def holds(self, pid, vid): return False                                            # taken out by hand since the reading
    yt = Gone(pl, f)
    cleanup.run(_cfg(), yt=yt)
    assert not yt.log

    class Lossy(FakeYT):
        lost = False
        def insert(self, pid, vid, position=None):
            item = super().insert(pid, vid, position)
            if not self.lost:
                self.lost = True
                self.pl[pid] = [r for r in self.pl[pid] if r["item"] != item]               # YouTube said yes, and it is not there
            return item
    yt = Lossy({"PL19": [], "PL20": [row("i1", "m1", "M", "A - Topic")], "PL21": []}, {"m1": facts("M", "A - Topic")})
    write_json(Y.YEAR_CACHE, {item_key("A", "M"): _fresh(musicbrainz=2019, deezer=2019)})
    report = cleanup.run(_cfg(), yt=yt, force=True)
    assert [r["videoId"] for r in yt.pl["PL19"]] == ["m1"] and report["unconfirmed"] == [] and len([e for e in read_json(cleanup.LEDGER_PATH, []) if e["op"] == "insert"]) == 2
    assert util and evidence
