"""New music first: more songs from kept releases, the core watch and its arrivals, the lane, silent sources."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

import discovery.util as util
from discovery import build, carryover, new_releases, resolve
from discovery.models import Item
from discovery.rotation import Rotation
from discovery.score import dedupe

TODAY = date.today()
NOW_MS = (TODAY - date(1970, 1, 1)).days * 86_400_000
ATV = resolve.ATV


@pytest.fixture()
def caches(tmp_path, monkeypatch):
    from discovery import sources
    from discovery.sources import kept_releases, ytmusic_artists
    monkeypatch.setattr(resolve, "YT_CACHE", tmp_path / "youtube.json")
    monkeypatch.setattr(kept_releases, "CACHE", tmp_path / "kept_releases.json")
    monkeypatch.setattr(ytmusic_artists, "CACHE", tmp_path / "ytmusic_artists.json")
    monkeypatch.setattr(sources, "HEALTH_PATH", tmp_path / "source_health.json")
    monkeypatch.setattr(sources, "HEALTH", {})
    return tmp_path


def _track(title, vid, views=None, artist="Jungle", kind=ATV, length="3:30"):
    return {"videoId": vid, "title": title, "artists": [{"name": artist}], "duration": length, "videoType": kind, "views": views, "isAvailable": True}


class AlbumYT:
    def __init__(self, tracks):
        self.tracks, self.opened = tracks, []

    def get_album_browse_id(self, playlist):
        return "MPREb_" + playlist[-1]

    def get_album(self, bid):
        self.opened.append(bid)
        return {"title": "Volcano", "type": "Album", "year": str(TODAY.year), "audioPlaylistId": "OLAK5uy_a", "tracks": self.tracks, "thumbnails": [{"url": "https://x/a.jpg"}]}


def _rated(title, decision, vid, days_ago=1):
    it = Item(artist="Jungle", title=title)
    return it.key, {"decision": decision, "videoId": vid, "artist": "Jungle", "title": title, "at": NOW_MS - days_ago * 86_400_000, "year": TODAY.year}


def test_a_kept_song_brings_the_rest_of_its_release(caches, monkeypatch):
    from discovery.sources import kept_releases
    ratings = dict([_rated("Candle Flame", "up", "v1"), _rated("Dominoes", "down", "v2")])
    util.write_json(resolve.YT_CACHE, {k: {"seen": TODAY.isoformat(), "yt": {"videoId": r["videoId"], "albumBrowseId": "OLAK5uy_a", "year": str(TODAY.year), "trackCount": 9}}
                                       for k, r in ratings.items()})
    yt = AlbumYT([
        _track("Candle Flame", "v1", "9M plays"), _track("Candle Flame (Instrumental)", "v1i", "8M plays"), _track("Dominoes", "v2", "7M plays"),
        _track("Back On 74", "v3", "120M plays"), _track("Coming Back", "v4", "900K plays"), _track("Us Against the World", "v5", "1.5M plays"),
        _track("Good At Breaking Hearts", "v6", "2M plays", kind=resolve.OMV), _track("Intro", "v7", "3M plays", length="0:40"),
        _track("Guest Song", "v8", "4M plays", artist="Somebody Else"), _track("Candle Flame (Roosevelt Remix)", "v9", "1M plays"),
    ])
    monkeypatch.setattr(resolve, "ytmusic", lambda cfg: yt)
    cfg = util.load_config()
    out = kept_releases.fetch(cfg, {"ratings": ratings, "saved": {}}, None)
    # the most played first; not a version of a rated song, the video, the interlude or the guest's own track; three at a time
    assert [i.display_title for i in out] == ["Back On 74", "Us Against the World", "Candle Flame (Roosevelt Remix)"]
    assert out[0].sources == ["ytmusic:kept"] and out[0].from_kept == "Volcano" and resolve.is_audio(out[0].youtube) and out[0].stated_year == TODAY.year
    assert yt.opened == ["MPREb_a"]
    # rated away, the next in line come up, from the cache alone
    ratings.update([_rated("Back On 74", "up", "v3")])
    assert [i.title for i in kept_releases.fetch(cfg, {"ratings": ratings, "saved": {}}, None)][:1] == ["Us Against the World"] and len(yt.opened) == 1
    # two more skips than keeps and the release is left alone
    ratings.update([_rated(f"Skip {n}", "down", f"s{n}") for n in range(3)])
    rows = {k: {"yt": {"albumBrowseId": "OLAK5uy_a", "year": TODAY.year}} for k in ratings}
    util.write_json(resolve.YT_CACHE, {k: {**v, "seen": TODAY.isoformat()} for k, v in rows.items()})
    assert kept_releases.fetch(cfg, {"ratings": ratings, "saved": {}}, None) == []


def test_kept_release_seeds_are_recent_keeps_of_the_window_with_more_than_one_track():
    from discovery.sources.kept_releases import plays, seeds
    ratings = {"a": {"decision": "up", "artist": "A", "at": 100}, "b": {"decision": "down", "artist": "B", "at": 100}, "c": {"decision": "up", "artist": "C", "at": 1},
               "d": {"decision": "up", "artist": "D", "at": 100}, "e": {"decision": "up", "artist": "E", "at": 100}, "f": {"decision": "up", "artist": "F", "at": 200}}
    rows = {k: {"yt": {"albumBrowseId": f"MPRE{k}", "year": "2025"}} for k in ratings}
    rows["d"]["yt"]["trackCount"] = 1
    rows["e"]["yt"]["year"] = "2009"
    assert [s["artist"] for s in seeds(ratings, rows, since_year=2021, kept_after_ms=50)] == ["F", "A"]
    assert (plays("1.2M plays"), plays("431K"), plays("1,234 plays"), plays(None)) == (1_200_000, 431_000, 1234, 0)


def test_another_song_from_a_release_never_swallows_the_release():
    song = Item(artist="Jungle", title="Back On 74", release="Volcano", sources=["ytmusic:kept"], from_kept="Volcano")
    album = Item(artist="Jungle", title="Volcano", kind="release", release="Volcano", sources=["ytmusic"])
    assert len(dedupe([song, album])) == 2


def test_the_core_is_checked_every_run_and_a_new_release_is_dated_by_its_arrival(caches, monkeypatch):
    from discovery.sources import ytmusic_artists as yta
    names = ["Core One", "Core Two", "Tail A", "Tail B", "Tail C"]
    profile = {"artists": {util.norm(n): {"name": n, "affinity": 1 - i / 10, "kind": "direct"} for i, n in enumerate(names)},
               "ratings": {"x": {"decision": "up", "artist": "New Love & Core One", "at": NOW_MS}, "y": {"decision": "up", "artist": "Long Ago", "at": 5}}}
    pages = {n: [("Old", "MPREold" + n)] for n in [*names, "New Love"]}
    looked: list[str] = []

    class YT:
        def search(self, q, filter=None, limit=None):
            return [{"artist": q, "browseId": q}]

        def get_artist(self, bid):
            looked.append(bid)
            return {"singles": {"results": [{"title": t, "year": str(TODAY.year), "browseId": b} for t, b in pages[bid]]}}
    monkeypatch.setattr(yta, "ytmusic", lambda cfg: YT())
    cfg = util.load_config()
    cfg["sources"]["ytmusic_artists"].update(core=2, top_artists=1, workers=2)
    first = yta.fetch(cfg, profile, None)
    assert sorted(looked) == ["Core One", "Core Two", "New Love", "Tail A"] and not any(i.arrived for i in first)      # a first look dates nothing
    looked.clear()
    pages["Core Two"].append(("Out Today", "MPREnew"))
    second = yta.fetch(cfg, profile, None)
    assert sorted(looked) == ["Core One", "Core Two", "New Love", "Tail B"]
    assert [(i.title, i.arrived) for i in second if i.arrived] == [("Out Today", TODAY)]
    # it keeps the day it arrived on later runs
    stored = util.read_json(yta.CACHE, {})
    stored["known"]["core two"]["ids"]["MPREnew"] = (TODAY - timedelta(days=3)).isoformat()
    util.write_json(yta.CACHE, stored)
    assert [i.arrived for i in yta.fetch(cfg, profile, None) if i.title == "Out Today"] == [TODAY - timedelta(days=3)]


def test_an_arrival_never_waits_its_turn_and_survives_the_carry_over():
    ratings = {"r": {"decision": "down", "artist": "Jungle", "at": NOW_MS}}
    rot = Rotation.from_ratings(util.load_config(), ratings)
    new = Item(artist="Jungle", title="Out Today", arrived=TODAY, stated_year=TODAY.year)
    assert rot.wait_days(new) == 0 and rot.wait_days(Item(artist="Jungle", title="January", stated_year=TODAY.year)) > 0
    old = Item(artist="Jungle", title="Reissued", arrived=TODAY, release_date=TODAY - timedelta(days=900))
    assert rot.wait_days(old) > 0                                            # a stated release date outranks the arrival
    assert carryover.item_from(carryover._compact(new)).arrived == TODAY
    assert build._public_item(new, None).get("arrived") is None


def test_the_day_is_dealt_with_this_years_music_from_the_top():
    cfg = {"new_releases": {"enabled": True, "share": 0.5}, "ranking": {"fresh_days": 90}}
    today = date(2026, 12, 21)
    old = [Item(artist=f"O{i}", title="x", year=2007, score=9 - i / 10) for i in range(10)]
    new = [Item(artist=f"N{i}", title="x", year=2026, score=4 - i / 10) for i in range(4)]
    reissue = Item(artist="R", title="x", year=2026, reissue_year=2026, score=3)
    out = new_releases.lead([*old, *new, reissue], cfg, today)
    assert [i.artist for i in out[:8]] == ["N0", "O0", "N1", "O1", "N2", "O2", "N3", "O3"] and out[-1] is reissue
    assert [i.score for i in out] == sorted((i.score for i in out), reverse=True)              # the site's sort by score keeps the deal
    # one that outranks its neighbours is not held back to its share
    strong = [Item(artist=f"S{i}", title="x", year=2026, score=20 - i) for i in range(3)]
    assert [i.artist for i in new_releases.lead([*strong, *old], cfg, today)[:3]] == ["S0", "S1", "S2"]


def test_last_years_undated_releases_stay_current_into_january():
    cfg = {"ranking": {"fresh_days": 90}, "backfill": {"years": 5}}
    it = Item(artist="A", title="B", stated_year=2026)
    assert build.is_fresh(it, cfg, date(2027, 1, 2)) and new_releases.is_current(it, cfg, date(2027, 1, 2))
    assert not build.is_fresh(it, cfg, date(2027, 6, 1)) and not new_releases.is_current(it, cfg, date(2027, 6, 1))


def test_a_release_just_out_needs_less_to_join_the_day():
    class Model:
        base = 0.25
    cfg = util.load_config()
    cfg["quality"].update(floor=0.6, new_floor=0.4, new_days=30, min_cards=0, long_shots=0)
    just_out = Item(artist="A", title="new", keep_p=0.12, arrived=TODAY)
    unlikely = Item(artist="B", title="new but no", keep_p=0.05, arrived=TODAY)
    older = Item(artist="C", title="old", keep_p=0.12, year=2007, release_date=TODAY, date_kind="sighting")
    day, stats, _ = build.quality_day([just_out, unlikely, older], cfg, {"model": Model(), "history": None}, 400, TODAY)
    assert day == [just_out] and stats["just_out"] == 1 and stats["held"] == 2


def test_a_source_that_answers_with_nothing_turns_red(caches):
    from discovery import sources
    sources.report("bandcamp", True, entries=700, kept=700)
    sources.report("Quiet Blog", True, entries=20, kept=0)
    assert sources.flag_silent(TODAY) == []
    sources.report("bandcamp", True)
    assert sources.flag_silent(TODAY + timedelta(days=6)) == []
    sources.report("bandcamp", True)
    assert sources.flag_silent(TODAY + timedelta(days=7)) == ["bandcamp"]
    assert sources.HEALTH["bandcamp"]["ok"] is False and TODAY.isoformat() in sources.HEALTH["bandcamp"]["error"] and sources.HEALTH["Quiet Blog"]["ok"]


def test_bandcamp_answers_without_releases_are_an_error(caches):
    from discovery import sources
    from discovery.sources import bandcamp

    class Http:
        def post(self, *a, **k):
            return {"results": [], "cursor": None}
    assert bandcamp.fetch({"sources": {"bandcamp": {"tags": ["nu-disco"]}}}, {}, Http()) == []
    assert sources.HEALTH["bandcamp"]["ok"] is False and "2 answers with no release" in sources.HEALTH["bandcamp"]["error"]


def test_bandcamp_reads_the_renamed_fields_and_the_album_artist(caches):
    from discovery.sources import bandcamp
    row = {"itemType": "a", "title": "Falling in Love", "itemUrl": "https://label.bandcamp.com/album/falling?from=discover_page", "primaryImage": {"imageId": 27},
           "albumArtist": "Firefly", "bandName": "Some Label", "bandLocation": "Milan, Italy", "releaseDate": f"{TODAY.isoformat()} 00:00:00 UTC", "trackCount": 6,
           "playerData": {"title": "Falling in Love (Extended Version)", "artistName": "Firefly"}}

    class Http:
        def post(self, *a, **k):
            return {"results": [row, {**row, "itemUrl": "https://act.bandcamp.com/album/own", "albumArtist": None, "bandName": "The Act"}]}
    out = bandcamp.fetch({"sources": {"bandcamp": {"tags": ["italo-disco"], "slices": ["new"]}}}, {}, Http())
    assert [i.artist for i in out] == ["Firefly", "The Act"] and out[0].title == "Falling in Love (Extended Version)" and out[0].release == "Falling in Love"
    assert out[0].release_date == TODAY and out[0].release_type == "EP" and out[0].links == {"bandcamp": "https://label.bandcamp.com/album/falling"}
    assert out[0].artwork.endswith("a27_7.jpg")


def test_the_model_knows_your_record_with_a_release():
    from discovery.model import Record, StationTimeline, features
    rec = Record()
    rec.add("Jungle", True, release="Volcano")
    rec.add("Jungle", False, release="Volcano")

    def x(release):
        return features(artist="Jungle", title="t", sources=[], year=2026, kind="direct", affinity=1.0, key=None, at_ms=0, this_year=2026, record=rec, library={},
                        kept_since={}, timeline=StationTimeline(), release=release)
    assert (x("Volcano")["r_up"], x("Volcano")["r_dn"]) == (1.0, 0.25) and "r_up" not in x("Loving In Stereo") and "r_dn" not in x(None)
