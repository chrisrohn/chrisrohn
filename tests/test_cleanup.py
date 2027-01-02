"""The nightly clean-up (discovery/cleanup.py) against a fake YouTube: what stays, what goes, where it is filed, and why."""
from __future__ import annotations

import pytest

from discovery import cleanup, unavailable, util
from discovery import years as Y
from discovery.editions import edition_of, same_recording, song_key, variation_of
from discovery.util import item_key, read_json, write_json

TOPIC = "MUSIC_VIDEO_TYPE_ATV"


@pytest.fixture
def box(tmp_path, monkeypatch):
    data, site = tmp_path / "data", tmp_path / "site" / "data"
    (data / "cache").mkdir(parents=True)
    site.mkdir(parents=True)
    for mod, name, path in [(cleanup, "STATE_PATH", data / "cleanup_state.json"), (cleanup, "LEDGER_PATH", data / "cleanup_log.json"),
                            (cleanup, "REPORT_PATH", site / "cleanup.json"), (cleanup, "PROFILE_PATH", data / "profile.json"),
                            (cleanup, "RATINGS_PATH", data / "ratings.json"), (cleanup, "RETIRED_PATH", data / "cleanup_retired_marks.json"), (cleanup, "COUNTERPARTS", data / "cache" / "counterparts.json"),
                            (cleanup, "SITE_DATA_DIR", site), (Y, "YEAR_CACHE", data / "cache" / "years.json"),
                            (unavailable, "CACHE", data / "cache" / "counterparts.json"), (unavailable, "REPORT", site / "unavailable.json"),
                            (util, "SITE_DATA_DIR", site)]:
        monkeypatch.setattr(mod, name, path)
    import discovery.learn as learn
    monkeypatch.setattr(learn, "RATINGS_PATH", data / "ratings.json")
    return tmp_path


class FakeYT:
    """Playlists as {pid: [row]}, facts as {vid: facts}; counts units like the Data API."""

    def __init__(self, playlists: dict[str, list[dict]], facts: dict[str, dict], search: dict[str, list[str]] | None = None):
        self.pl, self.facts, self.searches = playlists, facts, search or {}
        self.units, self.budget, self.region, self.n = 0, 40000, "US", 0
        self.log: list[tuple] = []

    def playlist_rows(self, pid):
        self.units += 1
        return [dict(r, position=i) for i, r in enumerate(self.pl[pid])]

    def videos(self, ids):
        self.units += 1
        return {v: self.facts.get(v, {"missing": True}) for v in ids}

    def holds(self, pid, vid):
        self.units += 1
        return any(r["videoId"] == vid for r in self.pl[pid])

    def insert(self, pid, vid, position=None):
        self.units += 50
        self.n += 1
        item = f"new{self.n}"
        row = {"item": item, "videoId": vid, "title": self.facts[vid]["title"], "channel": self.facts[vid]["channel"], "added": "2026-11-28T00:00:00Z"}
        self.pl[pid].insert(position if position is not None else len(self.pl[pid]), row)
        self.log.append(("insert", pid, vid))
        return item

    def delete(self, item):
        self.units += 50
        for pid, rows in self.pl.items():
            for r in rows:
                if r["item"] == item:
                    rows.remove(r)
                    self.log.append(("delete", pid, r["videoId"]))
                    return True
        return False

    def search(self, q, n=10):
        self.units += 100
        return next((ids for k, ids in self.searches.items() if k in q), [])

    channel = ("UCLyRuumpAkAqDKe3nmFZljw", "Indie Discotheque")   # the channel config.yaml says owns the playlists

    def whoami(self):
        self.units += 1
        return self.channel


def row(item, vid, title, channel, added="2020-06-01T00:00:00Z"):
    return {"item": item, "videoId": vid, "title": title, "channel": channel, "added": added}


def facts(title, channel, seconds=200, **kw):
    return {"title": title, "channel": channel, "topic": channel.endswith(" - Topic"), "seconds": seconds, "published": None, "views": 10,
            "embeddable": True, "private": False, "rejected": False, "blocked": False, "age": False, **kw}


def _cfg():
    cfg = util.load_config()
    cfg["youtube_music"] = {**(cfg.get("youtube_music") or {}), "playlists": {"2019": "PL19", "2020": "PL20", "2021": "PL21"}}
    cfg["cleanup"] = {"year_lookup_minutes": 0, "counterpart_lookups": 0}
    return cfg


def test_editions_tell_takes_apart_and_keep_the_regular_version():
    assert variation_of("Lovers") == variation_of("Lovers (Radio Edit)") == variation_of("Lovers (Extended Mix)") == "original"
    assert edition_of("Lovers (Radio Edit)")["form"] == "radio" and edition_of("Lovers (Extended Mix)")["form"] == "extended"
    # one remixer's remix is one take whatever its length; two remixers' are two takes
    assert variation_of("Chase (Fred Falke Remix)") == variation_of("Chase (Fred Falke Extended Mix)") == variation_of("Chase (Fred Falke Remix) [Radio Edit]") == "remix:fred falke"
    assert variation_of("High (Miami Horror Remix)") != variation_of("High (Aaron Hibell Remix)")
    # credit variants and spellings no longer split a song
    assert song_key("Aili & Orson", "Takoyaki") == song_key("Aili", "Takoyaki")
    assert song_key("The Drums", "Let's Go Surfing") == song_key("The Drums", "Lets Go Surfing")
    assert song_key("Glen Check (글렌체크)", "Paint It Gold") == song_key("Glen Check", "Paint It Gold")
    assert song_key("Julian Sanza Feat.Future Feelings", "The Feeling") == song_key("Julian Sanza", "The Feeling")
    assert song_key("Featherweight", "X") != song_key("", "X")
    # a remix is never the original's recording, nor the original a remix's
    assert not same_recording("Song", "Song (X Remix)") and not same_recording("Song (X Remix)", "Song")
    assert same_recording("Song (X Remix)", "Song (X Extended Remix)") and same_recording("Song - 2011 Remaster", "Song")


def test_years_take_the_earliest_release_never_the_future_and_remixes_their_own():
    # the single a year before the album beats the album's recording-level date; a store date ten years earlier does not
    assert Y.decide_found({"musicbrainz": 2025, "deezer": 2024}) == (2024, "deezer")
    assert Y.decide_found({"musicbrainz": 2025, "deezer": 2015}) == (2025, "musicbrainz")
    assert Y.year_strength({"musicbrainz": 2025, "deezer": 2024}, 2024) == "strong"
    assert Y.year_strength({"musicbrainz-search": 2020}, 2020) == "weak"
    assert Y.year_strength({"musicbrainz-search": 2020, "itunes": 2020}, 2020) == "strong"
    # an announced album is not a release year
    assert Y.decide_found({"musicbrainz-search": 2999})[0] is None
    # the catalogue's original does not date the remix: ListenBrainz mapping to the original is refused
    assert not Y._title_ok("Lovers", "Lovers (Fred Falke Remix)")
    assert Y._title_ok("Lovers (Fred Falke remix)", "Lovers (Fred Falke Remix)")
    # a remix's own release group counts for the remix
    rec = {"releases": [{"date": "2019-05-01", "release-group": {"secondary-types": ["Remix"]}}, {"date": "2021-01-01", "release-group": {}}]}
    assert Y._earliest_from_releases(rec, "remix") == "2019-05-01" and Y._earliest_from_releases(rec) == "2021-01-01"
    assert Y.verdict({"v": 2, "found": {"musicbrainz": 2020}})["current"] is False
    assert Y.verdict({"v": 2, "m": Y.MATCH_VERSION, "found": {"musicbrainz": 2020}}) == {"year": 2020, "source": "musicbrainz", "strength": "strong", "current": True, "agree": 1}


def library():
    pl = {
        "PL19": [row("i4", "b1", "Jungle - Casio (Official Video)", "Jungle"),
                 row("i9", "e2", "Song", "X - Topic"),
                 row("i10", "g1", "Twice", "G - Topic"), row("i11", "g2", "Twice (Radio Edit)", "G - Topic"),
                 row("i12", "r1", "Fashion (2011 Remaster)", "Bowie - Topic"), row("i13", "r2", "Fashion", "Bowie - Topic"),
                 row("i14", "h1", "Only (Radio Edit)", "H - Topic")],
        "PL20": [row("i1", "a1", "Lovers", "Roosevelt - Topic"), row("i2", "a2", "Lovers (Radio Edit)", "Roosevelt - Topic"),
                 row("i15", "j1", "Grown Up", "J - Topic")],
        "PL21": [row("i3", "a1", "Lovers", "Roosevelt - Topic", added="2021-03-01T00:00:00Z"),
                 row("i5", "c1", "High (Miami Horror Remix)", "Phantogram - Topic"), row("i6", "c2", "High (Aaron Hibell Remix)", "Phantogram - Topic"),
                 row("i7", "d1", "Searching For", "Flevans - Topic"), row("i16", "f1", "Tune", "Z - Topic"),
                 row("i8", "e1", "Song (Y Remix)", "X - Topic", added="2022-01-01T00:00:00Z")],
    }
    f = {r["videoId"]: facts(r["title"], r["channel"]) for rows in pl.values() for r in rows}
    f["b1"] = facts("Jungle - Casio (Official Video)", "Jungle", seconds=230)
    f["b1a"] = facts("Casio", "Jungle - Topic", seconds=205)
    f["d1"]["blocked"] = True
    f["d2"] = facts("Searching For", "Flevans - Topic", seconds=205)
    f["d3"] = facts("Searching For (Live)", "Flevans - Topic", seconds=205)
    f["j1"]["age"] = True
    return pl, f


def test_the_nightly_run_keeps_one_good_copy_of_each_take_in_its_verified_year(box):
    write_json(Y.YEAR_CACHE, {
        item_key("Roosevelt", "Lovers"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 2020, "deezer": 2020}},
        item_key("X", "Song"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 2019, "discogs": 2019}},
        item_key("X", "Song (Y Remix)"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 2019, "deezer": 2019}},           # the remix's own year, not the 2021 it is filed in
        item_key("Z", "Tune"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz-search": 2020}},              # weak: never moved
    })
    write_json(cleanup.COUNTERPARTS, {"audio:b1": {"seen": "2026-11-28", "at": "2026-11-28", "alt": {"videoId": "b1a", "title": "Casio", "videoType": TOPIC}, "v": 2, "k": "audio"}})
    pl, f = library()
    yt = FakeYT(pl, f, search={"Flevans": ["d1", "d3", "d2"]})
    report = cleanup.run(_cfg(), yt=yt)
    held = {pid: [r["videoId"] for r in rows] for pid, rows in yt.pl.items()}

    # Lovers: the regular version stays in its verified 2020; the radio edit and the 2021 copy of the same upload go
    assert held["PL20"][:1] == ["a1"] and "a2" not in held["PL20"] and "a1" not in held["PL21"]
    # Casio: the official video swapped for its audio track, in its place
    assert held["PL19"][0] == "b1a" and "b1" not in held["PL19"]
    # two remixes by two hands: both stay
    assert {"c1", "c2"} <= set(held["PL21"])
    # the blocked track: replaced by the search's playable audio track of the same take (never the live one)
    assert "d2" in held["PL21"] and "d1" not in held["PL21"] and "d3" not in held["PL21"]
    # the remix filed in a later year moves to its own release's year; the original stays in its own
    assert "e1" in held["PL19"] and "e1" not in held["PL21"] and "e2" in held["PL19"]
    # the regular version over the radio edit; the original issue over the remaster; a radio edit alone stays
    assert "g1" in held["PL19"] and "g2" not in held["PL19"]
    assert "r2" in held["PL19"] and "r1" not in held["PL19"]
    assert "h1" in held["PL19"]
    # weak evidence never moves a song; an age-restricted track with nothing to replace it is not removed
    assert "f1" in held["PL21"] and "j1" in held["PL20"]
    issues = {(r["artist"], r["issue"]) for r in report["review"]}
    assert ("Z", "year-in-doubt") in issues and ("J", "no-replacement") in issues
    # every write logged with its reasons; every write confirmed by reading the playlists again
    log = read_json(cleanup.LEDGER_PATH, [])
    assert log and all(e["why"] for e in log) and report["unconfirmed"] == []
    assert any("radio edit" in e["why"] for e in log if e["videoId"] == "a2")
    assert report["mode"] == "live" and report["done"].get("audio") == 1 and report["done"].get("streamable") == 1 and report["done"].get("moves") == 1
    # the tab's reports are rewritten from tonight's reading
    dups = read_json(cleanup.SITE_DATA_DIR / "duplicates.json", {})
    assert not any(d["artist"] == "Roosevelt" for d in dups["duplicates"])
    # once a night: a second run the same Pacific day does nothing
    assert cleanup.run(_cfg(), yt=FakeYT(*library())) == {}


def test_curator_holds_and_the_safety_limits(box):
    write_json(Y.YEAR_CACHE, {})
    pl, f = library()
    # the curator's own holds count; the older automatic marks ("|ok", "unav:") are ignored
    write_json(cleanup.RATINGS_PATH, {"cleanup": {"holds": [f"{item_key('Roosevelt', 'Lovers')}|keep", "unavkeep:PL19:b1", f"{item_key('G', 'Twice')}|ok", "unav:PL19:r1"]}})
    cfg = _cfg()
    cfg["cleanup"]["max_removals_per_song"] = 0
    yt = FakeYT(pl, f)
    report = cleanup.run(cfg, yt=yt)
    held = {pid: [r["videoId"] for r in rows] for pid, rows in yt.pl.items()}
    assert {"a1", "a2"} <= set(held["PL20"]) and "a1" in held["PL21"]          # "keep as is": every copy kept
    assert cleanup.load_holds() == {f"{item_key('Roosevelt', 'Lovers')}|keep", "unavkeep:PL19:b1"}
    assert "b1" in held["PL19"]                                                # kept as the video
    assert not [e for e in yt.log if e[0] == "delete"]                         # nothing removed beyond the per-song limit
    assert any(r["issue"] == "many-copies" for r in report["review"])


def test_without_the_secrets_it_only_plans(box, monkeypatch):
    for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    write_json(cleanup.PROFILE_PATH, {"youtube": {"years": {"2020": "PL20"}, "entries": [
        {"year": "2020", "playlistId": "PL20", "position": 0, "videoId": "a1", "artist": "Roosevelt", "title": "Lovers", "videoType": TOPIC},
        {"year": "2020", "playlistId": "PL20", "position": 1, "videoId": "a2", "artist": "Roosevelt", "title": "Lovers (Radio Edit)", "videoType": TOPIC}]}})
    report = cleanup.run(_cfg())
    assert report["mode"] == "plan" and report["writes"] == 0
    assert [(p["cat"], [o["videoId"] for o in p["ops"]]) for p in report["plan"]] == [("dupes", ["a2"])]


def test_a_blocked_audio_track_gets_its_playable_video_not_nothing():
    """2026-11-28: none of 409 region-blocked audio tracks found a replacement, because the video found for each was
    swapped back to its audio side — the very track that will not play — and then dropped."""
    class YT:
        def search(self, q, filter=None, limit=None):
            if filter == "songs":
                return [{"resultType": "song", "title": "Searching For", "artists": [{"name": "Flevans"}], "videoId": "dead", "videoType": TOPIC}]
            return [{"resultType": "video", "title": "Flevans - Searching For (Official Video)", "artists": [{"name": "Flevans"}], "videoId": "omv", "videoType": "MUSIC_VIDEO_TYPE_OMV"},
                    {"resultType": "video", "title": "Flevans - Searching For (Live)", "artists": [{"name": "Flevans"}], "videoId": "live", "videoType": "MUSIC_VIDEO_TYPE_OMV", "isAvailable": True}]

        def get_watch_playlist(self, videoId=None, limit=1, **kw):
            return {"tracks": [{"videoId": videoId, "videoType": "MUSIC_VIDEO_TYPE_OMV", "counterpart": {"videoId": "dead", "videoType": TOPIC}}]}
    alt = unavailable.find_counterpart(YT(), "Flevans", "Searching For", "dead")
    assert alt and alt["videoId"] == "omv"
    # a remix is never the replacement for the original
    class Remix(YT):
        def search(self, q, filter=None, limit=None):
            return [{"resultType": "song", "title": "Searching For (X Remix)", "artists": [{"name": "Flevans"}], "videoId": "rmx", "videoType": TOPIC}] if filter == "songs" else []
    assert unavailable.find_counterpart(Remix(), "Flevans", "Searching For", "dead") is None


def test_the_sign_in_comes_from_either_set_of_secrets_and_must_own_the_playlists(box, monkeypatch):
    for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    # the ytmusicapi sign-in already stored in the repository is enough
    monkeypatch.setenv("YTMUSIC_OAUTH_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setenv("YTMUSIC_OAUTH_CLIENT_SECRET", "sec")
    monkeypatch.setenv("YTMUSIC_OAUTH_JSON", '{"access_token": "x", "refresh_token": "1//refresh-abc", "scope": "https://www.googleapis.com/auth/youtube", "expires_at": 1}')
    yt = cleanup.YouTube.from_env(1000)
    assert yt and (yt.client_id, yt.client_secret, yt.refresh_token) == ("cid.apps.googleusercontent.com", "sec", "1//refresh-abc")
    # the YT_* secrets win when both are set
    monkeypatch.setenv("YT_CLIENT_ID", "a"); monkeypatch.setenv("YT_CLIENT_SECRET", "b"); monkeypatch.setenv("YT_REFRESH_TOKEN", "c")
    assert cleanup.YouTube.from_env(1000).refresh_token == "c"
    # a sign-in for another channel never writes: the run only plans, and says why
    write_json(Y.YEAR_CACHE, {})
    pl, f = library()
    other = FakeYT(pl, f)
    other.channel = ("UCsomeoneelse", "Someone Else")
    report = cleanup.run(_cfg(), yt=other)
    assert report["mode"] == "plan" and report["sign_in"].startswith("wrong channel") and not other.log


def test_the_automatic_runs_only_plan_until_the_first_run_by_hand(box):
    write_json(Y.YEAR_CACHE, {})
    pl, f = library()
    yt = FakeYT(pl, f)
    report = cleanup.run(_cfg(), yt=yt, manual=False)
    assert report["mode"] == "plan" and report["sign_in"] == "ok" and report["armed"] is False and not yt.log
    report = cleanup.run(_cfg(), yt=yt, manual=True)              # Actions → Cleanup, unticked
    assert report["mode"] == "live" and yt.log and read_json(cleanup.STATE_PATH, {})["armed"] is True
    yt2 = FakeYT(*library())
    assert cleanup.run(_cfg(), yt=yt2, manual=False, force=True)["mode"] == "live"   # from then on the automatic runs write


def test_a_plan_only_run_still_reads_and_checks_everything_with_the_sign_in(box):
    write_json(Y.YEAR_CACHE, {})
    pl, f = library()
    yt = FakeYT(pl, f, search={"Flevans": ["d2"]})
    report = cleanup.run(_cfg(), yt=yt, plan_only=True)
    assert report["mode"] == "plan" and report["read_live"] is True and not yt.log        # nothing written
    assert report["library"]["checked"] == report["library"]["rows"] > 0                   # every copy asked about
    assert any(p["cat"] == "streamable" for p in report["plan"])                           # the search's replacement is in the plan
    assert report["plan"][0]["cat"] != "dupes" or {p["cat"] for p in report["plan"]} == {"dupes"}   # rare kinds first


def test_listenbrainz_is_asked_with_its_token_and_skipped_without_one(monkeypatch):
    seen = {}

    class Http:
        def get(self, url, **kw):
            seen.update(kw.get("headers") or {})
            return {"artist_credit_name": "Roosevelt", "recording_name": "Lovers", "recording_mbid": "m1"}
    assert Y.lb_identify(Http(), "Roosevelt", "Lovers")[1] == "matched" and seen["Authorization"] == "Token test-token"
    monkeypatch.delenv("LISTENBRAINZ_TOKEN")
    assert Y.lb_identify(Http(), "Roosevelt", "Lovers") == (None, "no token")


def test_a_musicbrainz_text_search_alone_is_cross_checked(monkeypatch):
    asked = []
    monkeypatch.setattr(Y, "lb_identify", lambda http, a, t: (None, "no token"))
    monkeypatch.setattr(Y, "mb_search_date", lambda http, a, t: "2025")
    monkeypatch.setattr(Y, "deezer_lookup", lambda http, a, t: (asked.append("deezer"), ("2025-03-07", None))[1])
    monkeypatch.setattr(Y, "itunes_date", lambda http, a, t: asked.append("itunes") or "2025-03-07")
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    monkeypatch.setattr(Y, "discogs_master", lambda http, a, t, tok: (asked.append("discogs"), (2025, "https://www.discogs.com/master/1"))[1])
    cfg = util.load_config()
    entry = Y.lookup_track(None, "Yelle", "On s'envoie en l'air", cfg)
    assert "deezer" in asked and "discogs" in asked          # the text search is checked by the others
    assert Y.verdict(entry)["strength"] == "strong" and Y.verdict(entry)["current"]


def test_listenbrainz_calls_carry_the_token_and_respect_its_rate_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(util, "CACHE_DIR", tmp_path)
    sent = []

    class Resp:
        status_code, content, text = 200, b"{}", "{}"
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-In": "7"}
        def json(self): return {}
        def raise_for_status(self): pass

    class Session:
        headers: dict = {}
        def request(self, method, url, **kw):
            sent.append((url, kw.get("headers") or {}))
            return Resp()
    h = util.Http("t")
    h.session = Session()
    h.get("https://api.listenbrainz.org/1/explore/fresh-releases/", cache=False)
    assert sent[0][1]["Authorization"] == "Token test-token"
    assert h.min_interval["api.listenbrainz.org"] >= 1.0                     # one call a second at most
    import time as _t
    assert h._last_call["api.listenbrainz.org"] > _t.monotonic() + 5          # the used-up window is waited out
    assert "( https://" in util.USER_AGENT                                    # Application/<version> ( contact-url )


def test_a_discogs_year_carries_its_page_for_the_attribution(monkeypatch):
    seen = {}

    class Http:
        def get(self, url, **kw):
            seen.update(kw.get("headers") or {})
            if "/masters/" in url:
                return {"tracklist": [{"title": "Discopolis"}]} if url.endswith("/456") else {"tracklist": [{"title": "Something Else"}]}
            seen["params"] = kw.get("params")
            return {"results": [{"title": "Lifelike - Discopolis", "year": "2004", "id": 123, "uri": "/master/123-Lifelike-Early-EP"},   # no such track on it
                                {"title": "Lifelike - Discopolis", "year": "2006", "id": 456, "uri": "/master/456-Lifelike-Discopolis"}]}
    # the 2004 master the search offered does not hold the track: the earliest master that does is the answer
    assert Y.discogs_master(Http(), "Lifelike", "Discopolis", "tok") == (2006, "https://www.discogs.com/master/456-Lifelike-Discopolis")
    assert seen["Authorization"] == "Discogs token=tok" and "token" not in seen["params"]   # the token never in the URL


def test_a_remix_is_dated_by_its_own_releases_not_its_release_groups_first_date():
    rec = {"releases": [{"date": "2023-05-01", "release-group": {"first-release-date": "2007-01-01", "secondary-types": []}}]}
    assert Y._earliest_from_releases(rec, "remix") == "2023-05-01"          # the Prospa remix on a new edition of the 2007 single
    assert Y._earliest_from_releases(rec) == "2007-01-01"                   # the original: its group's first issue counts


def test_no_replacement_is_said_only_after_a_search_and_a_search_is_remembered(box):
    write_json(Y.YEAR_CACHE, {})
    cfg = _cfg(); cfg["cleanup"]["search_units"] = 0                         # no search budget tonight
    pl, f = library()
    report = cleanup.run(cfg, yt=FakeYT(pl, f), plan_only=True)
    assert not any(r["issue"] == "no-replacement" for r in report["review"])    # not searched: waiting, not "none found"
    assert report["waiting"].get("unplayable, searched for a replacement on a later night")
    yt = FakeYT(*library(), search={"Flevans": ["d2"]})
    cleanup.run(_cfg(), yt=yt, plan_only=True, force=True)
    assert read_json(cleanup.COUNTERPARTS, {})["search:d1"]["alt"]["videoId"] == "d2"
    yt0 = FakeYT(*library())                                                  # a miss is remembered too: not searched again
    cleanup.run(_cfg(), yt=yt0, plan_only=True, force=True)
    missed = [k for k, v in read_json(cleanup.COUNTERPARTS, {}).items() if k.startswith("search:") and not v.get("alt")]
    assert missed and all(read_json(cleanup.COUNTERPARTS, {})[k].get("r") == unavailable.SEARCH_RULES for k in missed)
    assert yt0.units < 100                                                    # no search at all: every take remembered
    again = FakeYT(*library(), search={"Flevans": ["d2"]})
    report = cleanup.run(_cfg(), yt=again, plan_only=True, force=True)
    assert again.units < yt.units and any(p["cat"] == "streamable" for p in report["plan"])   # the remembered answer, no new search


def test_an_original_never_moves_later_and_a_doubt_is_no_question(box):
    """Twin Shadow "Shooting Holes" (2010) came back 2011: catalogues that missed the first release agree with each other."""
    pl = {"PL19": [], "PL20": [row("s1", "t1", "Shooting Holes", "Twin Shadow - Topic", added="2022-01-01T00:00:00Z")], "PL21": []}
    f = {"t1": facts("Shooting Holes", "Twin Shadow - Topic")}
    for found in ({"musicbrainz": 2021}, {"musicbrainz": 2021, "discogs": 2021, "deezer": 2021}):
        write_json(Y.YEAR_CACHE, {item_key("Twin Shadow", "Shooting Holes"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": found}})
        report = cleanup.run(_cfg(), yt=FakeYT(pl, f), plan_only=True, force=True)
        assert [r["issue"] for r in report["review"]] == ["year-in-doubt"] and not report["plan"]
    # a verdict from before the dates were kept moves nothing until it is looked up again
    write_json(Y.YEAR_CACHE, {item_key("Twin Shadow", "Shooting Holes"): {"v": 2, "m": Y.MATCH_VERSION, "found": {"musicbrainz": 2019, "discogs": 2019}}})
    report = cleanup.run(_cfg(), yt=FakeYT(pl, f), plan_only=True, force=True)
    assert not report["plan"] and report["waiting"] == {"years to be looked up under the current rules": 1}


def test_anything_released_before_the_first_year_files_into_it(box):
    """1979 holds everything from 1979 and before: a 1977 song filed in 1985 moves to 1979, one already there stays."""
    cfg = _cfg(); cfg["youtube_music"]["playlists"] = {"1979": "PL79", "1985": "PL85"}
    assert cfg["youtube_music"]["first_year"] == 1979 and util.filing_year(1977) == 1979 and util.filing_year("2001") == 2001
    pl = {"PL79": [row("s2", "o1", "Oxygene Part IV", "Jean-Michel Jarre - Topic", added="2015-01-01T00:00:00Z")],
          "PL85": [row("s1", "m1", "Magic Fly", "Space - Topic", added="2015-01-01T00:00:00Z")]}
    f = {"m1": facts("Magic Fly", "Space - Topic"), "o1": facts("Oxygene Part IV", "Jean-Michel Jarre - Topic")}
    write_json(Y.YEAR_CACHE, {item_key("Space", "Magic Fly"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 1977, "discogs": 1977}},
                              item_key("Jean-Michel Jarre", "Oxygene Part IV"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 1976, "discogs": 1976}}})
    report = cleanup.run(cfg, yt=FakeYT(pl, f), plan_only=True)
    assert report["review"] == []
    assert [(p["cat"], p["title"]) for p in report["plan"]] == [("moves", "Magic Fly")]
    move = report["plan"][0]
    assert move["keep"]["year"] == "1979" and [(o["op"], o["year"]) for o in move["ops"]] == [("insert", "1979"), ("delete", "1985")]
    assert any("released 1977" in w for w in move["why"])


def test_a_compilation_copy_is_not_the_original_issue():
    album = cleanup.Copy("1982", "P", "a", None, 0, "Yaz", "Don't Go", album="Upstairs at Eric's", vtype=TOPIC)
    best_of = cleanup.Copy("1982", "P", "b", None, 1, "Yaz", 'Don\'t Go ("Best Of")', album="The Best of Yazoo", vtype=TOPIC)
    assert cleanup._reissue_rank(album) == 0 and cleanup._reissue_rank(best_of) == 1
    assert min([best_of, album], key=lambda c: cleanup.rank(c, "1982", set())) is album


def test_the_earliest_release_of_the_song_not_of_the_one_recording_identified(monkeypatch):
    """Röyksopp "Running To The Sea": the upload is the 2014 album's recording, the song a 2012 single."""
    monkeypatch.setattr(Y, "lb_identify", lambda http, a, t: ({"recording_mbid": "album-rec"}, "matched"))
    monkeypatch.setattr(Y, "mb_recording", lambda http, mbid, own="": (2014, ["GBW231400034"]))
    monkeypatch.setattr(Y, "mb_search_date", lambda http, a, t: "2012-12-14")          # the single is another recording
    monkeypatch.setattr(Y, "deezer_lookup", lambda http, a, t: ("2014-11-04", "GBW231400034"))
    monkeypatch.setattr(Y, "mb_isrc_date", lambda http, i, title: "2014-11-10")
    monkeypatch.setattr(Y, "itunes_date", lambda http, a, t: None)
    entry = Y.lookup_track(None, "Röyksopp", "Running To The Sea", util.load_config())
    vd = Y.verdict(entry)
    assert vd["year"] == 2012 and vd["strength"] == "strong"                  # the single, two years before the album


def test_a_question_answered_with_keep_as_is_is_not_asked_again(box):
    """A verified year with no playlist can only be answered "keep as is": the hold must end the question, like the
    year hold ends a year question (2026-12-05: sixteen of them came back every night)."""
    pl = {"PL19": [], "PL20": [row("s1", "m1", "Magic Fly", "Space - Topic"), row("s2", "t1", "Shooting Holes", "Twin Shadow - Topic", added="2022-01-01T00:00:00Z")], "PL21": []}
    f = {"m1": facts("Magic Fly", "Space - Topic"), "t1": facts("Shooting Holes", "Twin Shadow - Topic")}
    write_json(Y.YEAR_CACHE, {item_key("Space", "Magic Fly"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 1977, "discogs": 1977}},
                              item_key("Twin Shadow", "Shooting Holes"): {"v": 2, "m": Y.MATCH_VERSION, "dates": {}, "found": {"musicbrainz": 2021}}})
    report = cleanup.run(_cfg(), yt=FakeYT(pl, f), plan_only=True)
    asked = {r["title"]: r for r in report["review"]}
    assert asked["Magic Fly"]["issue"] == "no-playlist" and asked["Magic Fly"]["year"] == 1979   # 1977 files into 1979
    write_json(cleanup.RATINGS_PATH, {"cleanup": {"holds": [f"{asked['Magic Fly']['key']}|keep"]}})
    report = cleanup.run(_cfg(), yt=FakeYT(pl, f), plan_only=True, force=True)
    assert "Magic Fly" not in {r["title"] for r in report["review"]} and not report["plan"]
    # and a year question ends with the year hold
    assert asked["Shooting Holes"]["issue"] == "year-in-doubt"
    write_json(cleanup.RATINGS_PATH, {"cleanup": {"holds": [f"{asked['Magic Fly']['key']}|keep", f"{asked['Shooting Holes']['key']}|yearok"]}})
    assert cleanup.run(_cfg(), yt=FakeYT(pl, f), plan_only=True, force=True)["review"] == []
