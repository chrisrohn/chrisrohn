"""Offline tests for the day's two rules: every date is an official release date (discovery/release_dates.py, the dates
years.py keeps), and the day is shared out and ordered by it (discovery/recency.py)."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from discovery import recency, release_dates, util, years
from discovery.models import Item

TODAY = date(2027, 1, 2)
ATV = "MUSIC_VIDEO_TYPE_ATV"


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(util, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(util, "CACHE_DIR", tmp_path / "data" / "cache")
    monkeypatch.setattr(util, "SITE_DATA_DIR", tmp_path / "site" / "data")
    monkeypatch.setattr(util, "SITE_DIR", tmp_path / "site")
    monkeypatch.setattr(years, "YEAR_CACHE", tmp_path / "data" / "cache" / "years.json")
    util.ensure_dirs()
    return tmp_path


def _played(monkeypatch, key, when):
    monkeypatch.setattr(release_dates, "_PLAYED", {"path": util.DATA_DIR / "catalog_scrobbles.json", "rows": {key: [int(datetime(*when, tzinfo=UTC).timestamp()), 0]}})


def _known(it, found=None, dates=None, **kw):
    util.write_json(years.YEAR_CACHE, {**util.read_json(years.YEAR_CACHE, {}), it.key: {"v": years.CACHE_VERSION, "m": years.MATCH_VERSION, "found": found or {}, "dates": dates or {}, **kw}})


def _settled(it, **scan):
    if scan:
        util.write_versioned(util.CACHE_DIR / release_dates.SCAN_FILE, release_dates.SCAN_VERSION, {"rows": {it.key: {"at": "2027-01-02", "seen": "2027-01-02", "dates": {}, "isrc": None, **scan}}})
    cfg = util.load_config()
    cfg["resolve"].update(max_year_lookups_per_run=0, max_ytmusic_date_lookups_per_run=0)
    years.verify_years([it], cfg, None, yt=False)
    release_dates.settle([it], TODAY)
    return it


# ---------- partial dates ----------

def test_partial_dates_stay_partial_and_the_earliest_says_as_much_as_it_can():
    assert [util.iso_date(x) for x in ("2026", "2026-05", "2026-05-03T07:00:00Z", "2026-13", "", None, "0000-00-00")] == ["2026", "2026-05", "2026-05-03", None, None, None, None]
    assert util.iso_start("2026") == date(2026, 1, 1) and util.iso_start("2026-05") == date(2026, 5, 1) and util.iso_start("soon") is None
    assert util.earliest_iso(["2026", "2026-05-03"]) == "2026-05-03"            # a bare year is not the 1st of January
    assert util.earliest_iso(["2026-05", "2026-05-09", "2026-05-03"]) == "2026-05-03"
    assert util.earliest_iso(["2026-04", "2026-05-03"]) == "2026-04" and util.earliest_iso([None, ""]) is None


def test_a_sighting_is_never_a_release_date_and_merging_keeps_the_first_release():
    blog = Item(artist="Chic", title="Le Freak", release_date=TODAY, date_kind="sighting", sources=["rss:Blog"])
    assert blog.stated == {} and blog.new_since() is None
    _settled(blog)
    assert blog.released is None and not release_dates.is_settled(blog, TODAY)
    single = Item(artist="Chic", title="Le Freak", release_date=date(2026, 10, 30), sources=["deezer"])
    album = Item(artist="Chic", title="Le Freak", release_date=date(2027, 1, 1), sources=["listenbrainz"])
    blog.merge(album)
    blog.merge(single)
    assert blog.release_date == date(2026, 10, 30) and blog.date_kind == "release"        # the single came first
    assert blog.stated == {"listenbrainz": "2027-01-01", "deezer": "2026-10-30"}


# ---------- what each source says ----------

def test_only_official_releases_date_a_recording():
    rel = lambda when, status, sec=(): {"date": when, "status": status, "release-group": {"first-release-date": when, "secondary-types": list(sec)}}  # noqa: E731
    rec = {"first-release-date": "2024-01-01", "releases": [rel("2024-01-01", "Promotion"), rel("2024-02-01", "Bootleg"), rel("2024-03-08", "Official"), rel("2024-03", "Official"),
                                                            rel("2023-01-01", "Official", ["Compilation"])]}
    assert years._earliest_from_releases(rec) == "2024-03-08"
    assert years._earliest_from_releases({"first-release-date": "2024-01-01", "releases": [rel("2024-01-01", "Promotion")]}) is None     # it never came out
    assert years._earliest_from_releases({"first-release-date": "2024", "releases": [rel("2024", "Official", ["Compilation"])]}) == "2024"


class Deezer:
    """Deezer's answers: search hits (title, album id, isrc), and the albums' dates."""
    def __init__(self, hits, albums):
        self.hits, self.albums, self.asked = hits, albums, []

    def get(self, url, params=None, **kw):
        self.asked.append((url, params))
        if url.endswith("/search"):
            return {"data": [{"id": n, "title": t, "artist": {"name": "Act"}, "album": {"id": a}, "isrc": i} for n, (t, a, i) in enumerate(self.hits)]}
        kind, when = self.albums[int(url.rsplit("/", 1)[1])]
        return {"record_type": kind, "release_date": when}


def test_deezer_gives_the_first_release_of_that_very_recording():
    http = Deezer([("Song", 1, "GBAAA2600001"), ("Song (X Remix)", 2, "GBAAA2600002"), ("Song", 3, "GBAAA2600001"), ("Song", 4, "GBAAA2600001"), ("Song", 5, None)],
                  {1: ("album", "2027-01-01"), 2: ("single", "2026-12-26"), 3: ("single", "2026-10-30"), 4: ("compile", "2026-01-01"), 5: ("album", "0000-00-00")})
    assert years.deezer_lookup(http, "Act", "Song") == ("2026-10-30", "GBAAA2600001")
    assert http.asked[0][1]["q"] == "Act Song"                                  # plain words: the field syntax answers with nothing
    assert years.deezer_lookup(http, "Act", "Song (X Remix)") == ("2026-12-26", "GBAAA2600002")


# ---------- the verdict ----------

def test_stores_a_few_days_apart_are_one_release_and_the_majority_names_the_day():
    last = date(2027, 1, 2)
    assert release_dates.pick({"deezer": "2014-11-04", "musicbrainz": "2014-11-10", "itunes": "2014-11-10"}, 2014, last) == ("2014-11-10", "musicbrainz", "high")
    assert release_dates.pick({"deezer": "2026-10-30", "itunes": "2026-12-25"}, 2026, last) == ("2026-10-30", "deezer", "medium")        # a single, then its album
    assert release_dates.pick({"musicbrainz": "2026", "deezer": "2026-12-18"}, 2026, last)[0] == "2026-12-18"
    assert release_dates.pick({"musicbrainz": "2026-12"}, 2026, last) == ("2026-12", "musicbrainz", "medium")
    assert release_dates.pick({"deezer": "2027-02-01"}, 2027, last) == (None, "", "low")                                               # not out yet
    assert release_dates.pick({"ytmusic-date": "2026-12-30"}, 2026, last) == ("2026-12-30", "youtube", "low")
    # one catalogue asked twice is one catalogue
    assert release_dates.pick({"listenbrainz": "2026-12-18", "deezer": "2026-12-18"}, 2026, last)[2] == "high"
    assert release_dates.pick({"deezer": "2026-12-18", "deezer-editorial": "2026-12-18"}, 2026, last)[2] == "medium"


def test_the_date_lies_in_the_year_it_is_filed_under():
    it = Item(artist="Act", title="Song", release_date=date(2026, 12, 20), sources=["deezer"])
    _known(it, {"musicbrainz": 2024, "deezer": 2024}, {"musicbrainz": "2024-05-03", "deezer": "2024-05-03"})
    _settled(it)
    assert it.year == 2024 and it.released == "2024-05-03" and it.released_confidence == "high"      # out again in December, first out in 2024
    # an older cache entry knows the year only: the year is all that is said
    old = Item(artist="Act", title="Other", sources=["radio:KEXP"], release_date=TODAY, date_kind="sighting")
    _known(old, {"musicbrainz": 1999})
    assert _settled(old).released == "1999" and release_dates.start_of(old) == date(1999, 1, 1)


def test_the_station_played_it_before_so_it_is_not_new(monkeypatch):
    it = Item(artist="Act", title="Song", release_date=date(2026, 12, 25), sources=["deezer"])
    _played(monkeypatch, it.key, (2014, 6, 1))
    _settled(it, dates={"deezer": "2026-12-25"})
    assert it.year is None and it.year_source == "played" and it.released is None and not release_dates.is_settled(it, TODAY)
    _known(it, {"musicbrainz": 2013, "deezer": 2026}, {"musicbrainz": "2013-09-02"})
    assert _settled(it, dates={"deezer": "2026-12-25"}).released == "2013-09-02"
    # a promo played some weeks early contradicts nothing
    _played(monkeypatch, it.key, (2026, 12, 1))
    _known(it, {"deezer": 2026}, {"deezer": "2026-12-25"})
    assert _settled(it).released == "2026-12-25"
    # and the clean-up never moves a song on a year the log rules out
    _played(monkeypatch, it.key, (2014, 6, 1))
    entry = {"v": years.CACHE_VERSION, "m": years.MATCH_VERSION, "found": {"musicbrainz": 2026, "deezer": 2026}}
    assert years.verdict(entry)["year"] == 2026 and years.verdict(entry, None, it.key)["year"] is None


def test_old_music_delivered_again_is_doubted():
    it = Item(artist="Act", title="Song", release_date=date(2026, 12, 25), sources=["deezer"])
    _settled(it, dates={"deezer": "2026-12-25"}, isrc="GBAAA9800001")
    assert it.date_doubt and it.released_confidence == "low" and not release_dates.is_settled(it, TODAY)
    _settled(it, dates={"deezer": "2026-12-25"}, isrc="GBAAA2400001")                    # two years ahead is ordinary
    assert not it.date_doubt and release_dates.is_settled(it, TODAY)
    assert years.year_strength({"musicbrainz": 2026, "deezer": 2026, "isrc": 1998}, 2026) == "weak"


def test_an_archive_take_and_a_bare_year_are_not_new():
    it = Item(artist="The Cramps", title="TV Set (1977 Alternate Version)", release_date=date(2026, 12, 18), sources=["deezer"]).normalize_credit()
    assert _settled(it, dates={"deezer": "2026-12-18"}).date_doubt == "its title says 1977" and not release_dates.is_settled(it, TODAY)
    year = Item(artist="Act", title="Song", stated_year=2027, sources=["ytmusic"])
    assert _settled(year, dates={}).released == "2027" and not release_dates.is_settled(year, TODAY)
    month = Item(artist="Act", title="Month", sources=["musicbrainz"], stated={"musicbrainz": "2026-12"})
    _settled(month, dates={})
    assert month.released == "2026-12" and release_dates.is_settled(month, TODAY) and recency.shelf_of(month, recency.settings({}), TODAY) == "3m"


# ---------- remixes: dated as themselves, never as their original ----------

REMIXES = ["Purple Disco Machine Remix", "Todd Terje Edit", "X Rework", "X Dub", "X Version", "X Extended Mix", "2026 Remix", "X Reimagined", "X Mash-Up", "X Retouch", "Remix"]


@pytest.mark.parametrize("take", REMIXES)
def test_a_modern_remix_is_never_matched_to_its_original(take):
    title = f"Blue Monday ({take})"
    assert not years._title_ok("Blue Monday", title) and not years._title_ok(title, "Blue Monday") and years._title_ok(title, title)
    it = Item(artist="New Order", title=title).normalize_credit()
    assert it.key != Item(artist="New Order", title="Blue Monday").key              # its own cache row, its own date
    assert years._title_ok(years.lookup_title(it), title)                            # asked for as that take, by name


def test_a_modern_remix_is_filed_in_its_own_year_by_every_source(monkeypatch):
    """A 2026 remix of a 1983 song: every catalogue also lists the original, and MusicBrainz files the remix in the 1983 single's group."""
    group = {"first-release-date": "1983-03-07", "secondary-types": []}
    recordings = [{"title": "Blue Monday", "artist-credit": [{"name": "New Order"}], "releases": [{"date": "1983-03-07", "status": "Official", "release-group": group}]},
                  {"title": "Blue Monday (X Remix)", "artist-credit": [{"name": "New Order"}], "releases": [{"date": "2026-12-18", "status": "Official", "release-group": group}]}]

    class Http:
        def get(self, url, params=None, **kw):
            if "metadata/lookup" in url:            # the fuzzy mapper answers with the original
                return {"artist_credit_name": "New Order", "recording_name": "Blue Monday", "recording_mbid": "orig"}
            if "musicbrainz.org" in url:
                return {"recordings": recordings}
            if url.endswith("/search") and "deezer" in url:
                return {"data": [{"id": 1, "title": "Blue Monday", "artist": {"name": "New Order"}, "album": {"id": 1}, "isrc": "GBAAP8300001"},
                                 {"id": 2, "title": "Blue Monday (X Remix)", "title_short": "Blue Monday", "artist": {"name": "New Order"}, "album": {"id": 2}, "isrc": "GBAAP2600001"}]}
            if "deezer" in url:
                return {"record_type": "single", "release_date": "1983-03-07" if url.endswith("/1") else "2026-12-18"}
            if "discogs" in url:
                return {"results": [{"id": 9, "title": "New Order - Blue Monday", "year": "1983"}], "tracklist": [{"title": "Blue Monday"}]}
            if "itunes" in url:
                return {"results": [{"trackName": "Blue Monday", "artistName": "New Order", "releaseDate": "1983-03-07T08:00:00Z"}]}
            return {}
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    cfg = util.load_config()
    remix = Item(artist="New Order", title="Blue Monday (X Remix)", sources=["rss:Blog"], youtube={"videoId": "v", "videoType": ATV}).normalize_credit()
    original = Item(artist="New Order", title="Blue Monday", sources=["rss:Blog"], youtube={"videoId": "w", "videoType": ATV})
    years.verify_years([remix, original], cfg, Http(), yt=False)
    release_dates.settle([remix, original], TODAY)
    assert (remix.year, remix.released) == (2026, "2026-12-18") and (original.year, original.released) == (1983, "1983-03-07")


def test_a_remix_dated_years_before_its_own_isrc_is_doubted_and_never_moved_on():
    it = Item(artist="New Order", title="Blue Monday (X Remix)", sources=["radio:KEXP"]).normalize_credit()
    entry = {"v": years.CACHE_VERSION, "m": years.MATCH_VERSION, "own": "remix", "found": {"musicbrainz": 1983, "isrc": 2026}}
    assert years.verdict(entry)["strength"] == "weak"
    assert years.verdict({**entry, "found": {"musicbrainz": 2026, "isrc": 2026}})["strength"] == "strong"
    _known(it, {"musicbrainz": 1983, "isrc": 2026}, {"musicbrainz": "1983"}, isrc="GBAAP2600001", own="remix")
    _settled(it)
    assert it.date_doubt and it.year_confidence == "low"


def test_a_second_look_adds_to_what_one_catalogue_said():
    old = {"v": years.CACHE_VERSION, "m": years.MATCH_VERSION, "found": {"musicbrainz-search": 2024}, "mbid": "x"}
    assert years.worth_another_look(old) and not years.worth_another_look({**old, "dates": {}}) and not years.worth_another_look({**old, "found": {"musicbrainz": 2024}})
    new = years.looked_again(old, {"v": years.CACHE_VERSION, "m": years.MATCH_VERSION, "found": {"deezer": 2024}, "dates": {"deezer": "2024-05-03"}})      # MusicBrainz was down tonight
    assert new["found"] == {"musicbrainz-search": 2024, "deezer": 2024} and new["mbid"] == "x" and years.verdict(new)["strength"] == "strong"


# ---------- the scan ----------

def test_the_scan_asks_once_for_what_may_be_recent(monkeypatch):
    asked = []
    monkeypatch.setattr(years, "deezer_lookup", lambda http, a, t: asked.append(t) or (("2026-12-18", "GBAAA2600001") if t != "Nobody Knows" else (None, None)))
    new = Item(artist="Act", title="New", stated_year=2026, youtube={"videoId": "v", "videoType": ATV})
    old = Item(artist="Act", title="Old", stated_year=2019)
    unknown = Item(artist="Act", title="Nobody Knows")
    cfg = util.load_config()
    cfg["resolve"]["youtube_music"] = False
    assert release_dates.scan([new, old, unknown], cfg, None, today=date.today()) == 2 and sorted(asked) == ["New", "Nobody Knows"]
    assert release_dates.scan([new, old, unknown], cfg, None, today=date.today()) == 0                                       # remembered
    assert release_dates.scan([new, old, unknown], cfg, None, today=date.today() + timedelta(days=4)) == 1 and asked[-1] == "Nobody Knows"     # no day yet: asked again


# ---------- the day ----------

def card(n, days, score=5.0, **kw):
    when = TODAY - timedelta(days=days)
    return Item(artist=f"Act {n}", title=f"Song {n}", score=score, released=when.isoformat(), year=when.year, released_confidence="high", date_checked=True, match_kind="direct", **kw)


def _cfg(**kw):
    cfg = util.load_config()
    cfg["recency"].update(min_cards=0, floor_cards=0, **kw)
    return cfg


def _mix(n2w, n3m, n1y, old):
    return [card(n, 1 + n % 14) for n in range(n2w)] + [card(1000 + n, 15 + n % 77) for n in range(n3m)] + [card(2000 + n, 93 + n % 270) for n in range(n1y)] + [card(3000 + n, 400 + n) for n in range(old)]


@pytest.mark.parametrize("supply", [(100, 100, 60, 900), (60, 500, 500, 500), (25, 10, 200, 900), (200, 0, 0, 900), (7, 300, 300, 900), (300, 300, 300, 10), (1, 0, 0, 50)])
def test_the_shares_hold_whatever_the_supply(supply):
    day, report, _ = recency.compose(_mix(*supply), [], _cfg(), {}, 400, TODAY)
    ages = [(TODAY - release_dates.start_of(i)).days for i in day]
    n = len(day)
    assert n and report["kept"] and not report["short"]
    for days, share in ((14, 0.25), (92, 0.5), (365, 0.65)):
        assert sum(a <= days for a in ages) >= share * n
    assert ages == sorted(ages)                                                      # newest official release at the top
    # the longest day the supply allows: one more card of the scarce kind is what would lengthen it
    assert n == min(400, sum(supply), supply[0] * 4, (supply[0] + supply[1]) * 2, int(sum(supply[:3]) / 0.65 + 1e-9))
    # the site's shortlist (the first ranks) has the same make-up
    for top in (20, 60):
        if n >= top:
            first = [a for a, i in zip(ages, day, strict=True) if i.rank <= top]
            assert len(first) == top and sum(a <= 14 for a in first) >= 0.25 * top - 1 and sum(a <= 92 for a in first) >= 0.5 * top - 1


def test_the_remainder_leans_to_the_last_three_years():
    day, report, _ = recency.compose(_mix(100, 100, 60, 0) + [card(3000 + n, 500 + n, score=4) for n in range(300)] + [card(4000 + n, 5000 + n, score=9) for n in range(300)], [], _cfg(), {}, 400, TODAY)
    rest = [i for i in day if i.tier == "older"]
    assert len(rest) == 140 and report["priority_since"] == 2024 and report["priority_count"] == 105                  # 75%, though the old songs rank higher


def test_what_cannot_be_dated_or_trusted_is_not_in_the_day():
    good = _mix(8, 8, 5, 11)
    undated = Item(artist="U", title="u", score=99)
    unchecked = card(1, 2, score=99)
    unchecked.date_checked = False
    doubted = card(2, 2, score=99, date_doubt="its ISRC was assigned in 1998")
    future = card(3, -5, score=99)
    day, report, _ = recency.compose([*good, undated, unchecked, doubted, future], [], _cfg(), {}, 400, TODAY)
    assert len(day) == 32 and report["undated"] == 4 and not {id(i) for i in day} & {id(i) for i in (undated, unchecked, doubted, future)}


class Model:
    base = 0.25


def _p(it, p):
    it.keep_p, it.score = p, 10 * p
    return it


def test_the_bar_is_lower_for_new_releases_and_a_thin_day_reaches_under_it():
    cfg = _cfg()
    cfg["quality"].update(floor=0.6, new_floor=0.4, new_days=92, long_shots=0)
    new_ok = [_p(card(1, 3), 0.12), _p(card(2, 3), 0.11)]
    new_low, old_ok, old_low = _p(card(3, 3), 0.05), _p(card(4, 900), 0.2), _p(card(5, 900), 0.12)
    pool = [*new_ok, new_low, old_ok, old_low]
    day, _, q = recency.compose(pool, [], cfg, {"model": Model()}, 400, TODAY)
    assert {i.key for i in day} == {i.key for i in [*new_ok, old_ok]} and q["bar"] == 0.15 and q["just_out"] == 2 and q["held"] == 2
    cfg["recency"]["min_cards"] = 4
    day, report, q = recency.compose(pool, [], cfg, {"model": Model()}, 400, TODAY)
    assert len(day) == 4 and q["thin_day"] == 1 and "under the usual bar: a thin day" in new_low.reasons and report["kept"]


def test_one_act_with_a_flood_of_releases_does_not_become_the_newest_share():
    held = [Item(artist="Flood", title=f"F{n}", released="2026-12-30", year=2026, date_checked=True, released_confidence="high") for n in range(8)]
    cfg = util.load_config()
    cfg["recency"].update(min_cards=40, floor_cards=0)
    day, _, _ = recency.compose(_mix(4, 20, 20, 90), held, cfg, {}, 400, TODAY)
    assert sum(i.artist == "Flood" for i in day) == 1 and len(day) == 20


def test_long_shots_are_drawn_by_the_date():
    cfg = _cfg()
    cfg["quality"].update(long_shots=0.1)
    draw = lambda today: {i.key for i in recency.compose([_p(card(n, 1 + n % 10), 0.4) for n in range(40)] + [_p(card(100 + n, 1 + n % 10), 0.01) for n in range(30)], [], cfg, {"model": Model()}, 400, today)[0] if i.long_shot}  # noqa: E731
    assert len(draw(TODAY)) == 4 and draw(TODAY) == draw(TODAY) != draw(TODAY + timedelta(days=1))


def test_newcomers_hold_their_share_and_must_fit():
    from discovery.history import StationHistory
    prof = {"history": StationHistory([["Act 1", "x", 400, True]]), "tags": {}}
    new = [Item(artist=f"New {n}", title=f"N{n}", score=1, released="2026-12-30", year=2026, date_checked=True, released_confidence="high", station_plays=0, fit=1.0, similar_to=["A – B"]) for n in range(20)]
    stray = Item(artist="Stray", title="S", score=99, released="2026-12-30", year=2026, date_checked=True, released_confidence="high", station_plays=0)
    cfg = _cfg()
    cfg["newcomers"]["share"] = 0.25
    day, report, _ = recency.compose([*[card(n, 3, station_plays=10) for n in range(400)], *new, stray], [], cfg, prof, 40, TODAY)
    assert sum(i.newcomer for i in day) == 10 == report["newcomers"]["shown"] and stray not in day and report["newcomers"]["unfitting"] == 1
    assert all(i.reasons[0] == "new to the station" for i in day if i.newcomer)


def test_what_only_a_weak_source_vouches_for_is_reserve():
    solid = [card(n, 3, sources=["deezer", "listenbrainz"]) for n in range(10)]
    weak = [card(100 + n, 3, score=9, sources=["listenbrainz"]) for n in range(10)]
    day, _, _ = recency.compose([*solid, *weak], [], _cfg(), {}, 400, TODAY)
    assert {i.key for i in day} == {i.key for i in solid}
    cfg = _cfg(); cfg["recency"]["min_cards"] = 12
    day, _, q = recency.compose([*solid, *weak], [], cfg, {}, 400, TODAY)
    assert len(day) == 12 and q["thin_day"] == 2
    cfg["recency"]["weak_sources"] = []
    assert len(recency.compose([*solid, *weak], [], cfg, {}, 400, TODAY)[0]) == 20


def test_a_day_with_next_to_nothing_new_still_has_a_feed_and_says_so():
    cfg = util.load_config()
    cfg["recency"].update(min_cards=50, floor_cards=20)
    day, report, _ = recency.compose(_mix(1, 0, 0, 100), [], cfg, {}, 400, TODAY)
    assert len(day) == 20 and report["short"] and not report["kept"]
