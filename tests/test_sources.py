"""Offline tests for the source plugins, the per-source look-back, the caches and the Http conditional / retry paths."""
from __future__ import annotations

import sys
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from discovery import util  # noqa: E402
from discovery.models import Item  # noqa: E402


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Redirect all on-disk state into a temp dir (the same set test_pipeline.py redirects, plus the source caches)."""
    monkeypatch.setattr(util, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(util, "CACHE_DIR", tmp_path / "data" / "cache")
    monkeypatch.setattr(util, "SITE_DIR", tmp_path / "site")
    monkeypatch.setattr(util, "SITE_DATA_DIR", tmp_path / "site" / "data")
    import discovery.resolve as resolve
    import discovery.sources.deezer as deezer
    import discovery.sources.youtube_channels as yc
    import discovery.sources.ytmusic_artists as yta

    monkeypatch.setattr(resolve, "YT_CACHE", tmp_path / "data" / "cache" / "youtube.json")
    monkeypatch.setattr(deezer, "ID_CACHE", tmp_path / "data" / "cache" / "deezer_artists.json")
    monkeypatch.setattr(yta, "CACHE", tmp_path / "data" / "cache" / "ytmusic_artists.json")
    monkeypatch.setattr(yc, "CACHE", tmp_path / "data" / "cache" / "yt_channels.json")
    util.ensure_dirs()
    yield tmp_path


PROFILE = {
    "artists": {
        "jungle": {"name": "Jungle", "affinity": 1.0, "kind": "direct", "mbid": "m-jungle", "via": []},
        "roosevelt": {"name": "Roosevelt", "affinity": 0.7, "kind": "direct", "mbid": "m-roosevelt", "via": []},
        "parcels": {"name": "Parcels", "affinity": 0.3, "kind": "similar", "mbid": "m-parcels", "via": ["Jungle"]},
        "tops": {"name": "TOPS", "affinity": 0.2, "kind": "genre", "mbid": "m-tops", "via": ["indie pop"]},
    },
    "mbid_index": {"m-jungle": "jungle", "m-roosevelt": "roosevelt"},
    "tags": {"nu disco": 1.0, "indie pop": 0.8},
    "saved": {},
}
TODAY = date.today()


def _cfg():
    return util.load_config()


class Recorder:
    """A fake Http that answers from a routing function and remembers every call."""

    def __init__(self, route):
        self.route, self.calls = route, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return self.route(url, kw)

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return self.route(url, kw)


# ---------------------------------------------------------------- look-back + versioned caches + negative cache


def test_source_days_falls_back_to_listenbrainz_then_ten():
    cfg = {"sources": {"rss": {"days": 21}, "listenbrainz_fresh": {"days": 90}, "deezer": {}}}
    assert util.source_days(cfg, "rss") == 21
    assert util.source_days(cfg, "deezer") == 90
    assert util.source_days({"sources": {"deezer": {}}}, "deezer") == 10
    assert util.source_days({}, "nothing", 7) == 7
    live = _cfg()
    for key, want in (("rss", 21), ("deezer", 45), ("radio", 14), ("youtube_channels", 30),
                      ("spotify", 30), ("reddit", 7), ("nts", 14), ("apple_music", 30), ("musicbrainz_artists", 60)):
        assert util.source_days(live, key) == want, key
    # the backfill window: how far the artist-watch sources reach when the current timeframe runs thin
    assert util.backfill_years(live) == 5 and util.backfill_since(live, date(2026, 9, 8)) == date(2021, 1, 1)
    assert util.backfill_years({}) == 0 and util.backfill_since({}) is None
    assert util.backfill_since({"backfill": {"years": 0}}) is None


def test_the_day_has_room_for_the_backfill_it_is_configured_to_make():
    """The fill aims at the day's size and never past it: `backfill.target` is the day (`ranking.max_items`, about
    400), a thin day can be filled most of the way from the older releases (`backfill.max`), and rotation takes
    waiting songs back before the day falls short of it (`rotation.min_cards`). The final list is cut to
    `max_items` by score, so a fill aimed past the cap would be thrown away, quietly."""
    live = _cfg()
    back = live["backfill"]
    day = live["ranking"]["max_items"]
    assert back["target"] <= day and back["max"] >= day // 2 and back["min"] <= back["max"]
    assert live["rotation"]["min_cards"] <= day
    # …and enough older candidates have to reach resolution to fill a day at all
    assert back["candidates"] >= back["max"]


def test_versioned_cache_helpers(sandbox):
    p = sandbox / "data" / "cache" / "x.json"
    util.write_json(p, {"a": 1}, compact=True)                          # written before stamps existed: version 1
    assert util.read_versioned(p, 1, {}) == {"a": 1}
    assert util.read_versioned(p, 2, {"fresh": True}) == {"fresh": True}   # mismatch, no migration: discarded
    assert util.read_versioned(p, 2, {}, migrate=lambda d, old: {**d, "migrated_from": old}) == {"a": 1, "migrated_from": 1}
    assert util.read_versioned(p, 2, {"x": 0}, migrate=lambda d, old: None) == {"x": 0}    # a migration that gives up
    util.write_versioned(p, 2, {"b": 2})
    assert util.read_json(p, {}) == {"v": 2, "b": 2}
    assert util.read_versioned(p, 2, {}) == {"b": 2}                    # the stamp never leaks into the map
    assert util.read_versioned(sandbox / "missing.json", 3, {"d": 1}) == {"d": 1}
    assert util.miss_expired({"miss": (TODAY - timedelta(days=31)).isoformat()}) and not util.miss_expired({"miss": TODAY.isoformat()})
    assert util.miss_expired({"miss": "garbage"}) and not util.miss_expired(123) and not util.miss_expired(None)


def test_deezer_negative_cache_migrates_and_expires(sandbox):
    from discovery.sources import deezer

    util.write_json(deezer.ID_CACHE, {"jungle": 11, "roosevelt": None}, compact=True)   # the old plain map: a miss cached for good
    searched = []

    def route(url, kw):
        if url.endswith("/search/artist"):
            searched.append(kw["params"]["q"])
            return {"data": []}
        return {"data": [{"title": "New EP", "record_type": "ep", "release_date": TODAY.isoformat(), "id": 5, "link": "https://deezer/5"}]}

    cfg = _cfg(); cfg["sources"]["deezer"]["editorial_genres"] = []; cfg["sources"]["deezer"]["kinds"] = ["direct"]
    out = deezer.fetch(cfg, PROFILE, Recorder(route))
    assert [i.title for i in out] == ["New EP"] and searched == []       # the hit survived the migration; the fresh miss is not retried
    stored = util.read_json(deezer.ID_CACHE, {})
    assert stored["v"] == deezer.ID_CACHE_VERSION and stored["jungle"] == 11 and stored["roosevelt"] == {"miss": TODAY.isoformat()}

    stored["roosevelt"] = {"miss": (TODAY - timedelta(days=40)).isoformat()}
    util.write_json(deezer.ID_CACHE, stored, compact=True)
    deezer.fetch(cfg, PROFILE, Recorder(route))
    assert searched == ["Roosevelt"]                                       # a month-old miss is asked again
    assert util.read_json(deezer.ID_CACHE, {})["roosevelt"] == {"miss": TODAY.isoformat()}


def test_deezer_own_days_window_and_editorial_skips(sandbox):
    from discovery.sources import deezer

    old = (TODAY - timedelta(days=40)).isoformat()

    def route(url, kw):
        if url.endswith("/search/artist"):
            return {"data": [{"name": "Jungle", "id": 1}]}
        if "/editorial/" in url:
            return {"data": [
                {"title": "Now That's What I Call Disco", "record_type": "compile", "release_date": TODAY.isoformat(), "artist": {"name": "Various"}, "id": 1},
                {"title": "Keep Moving (Sped Up)", "record_type": "single", "release_date": TODAY.isoformat(), "artist": {"name": "Speedy"}, "id": 2},
                {"title": "Hits (8-Bit Tribute)", "record_type": "album", "release_date": TODAY.isoformat(), "artist": {"name": "Bits"}, "id": 3},
                {"title": "Nightcore Mix", "record_type": "album", "release_date": TODAY.isoformat(), "artist": {"name": "NC"}, "id": 4},
                {"title": "Glow", "record_type": "album", "release_date": TODAY.isoformat(), "artist": {"name": "Someone"}, "id": 5},
            ]}
        return {"data": [{"title": "Older EP", "record_type": "ep", "release_date": old, "id": 9}]}

    cfg = _cfg(); cfg["sources"]["deezer"]["editorial_genres"] = [85]; cfg["sources"]["deezer"]["days"] = 45
    cfg["sources"]["deezer"]["kinds"] = ["direct"]; cfg["backfill"] = {"years": 0}
    out = deezer.fetch(cfg, PROFILE, Recorder(route))
    assert {(i.artist, i.title) for i in out} == {("Jungle", "Older EP"), ("Someone", "Glow")}
    cfg["sources"]["deezer"]["days"] = 10
    assert {i.title for i in deezer.fetch(cfg, PROFILE, Recorder(route))} == {"Glow"}   # the 40-day-old EP falls outside deezer's own window
    # …but with backfill on, an artist's older album is a candidate again (the editorial feed keeps its own window)
    cfg["backfill"] = {"years": 3}
    assert {i.title for i in deezer.fetch(cfg, PROFILE, Recorder(route))} == {"Older EP", "Glow"}
    # and the pool follows `kinds`: the similar and genre artists are searched too
    cfg["sources"]["deezer"]["kinds"] = ["direct", "similar", "genre"]
    rec = Recorder(route); deezer.fetch(cfg, PROFILE, rec)
    assert {c[1]["params"]["q"] for c in rec.calls if c[0].endswith("/search/artist")} >= {"Parcels", "TOPS"}


def test_ytmusic_artists_uses_region_client_and_dated_misses(sandbox, monkeypatch):
    from discovery.sources import ytmusic_artists as yta

    util.write_json(yta.CACHE, {"ids": {"jungle": "UCjungle", "roosevelt": ""}, "cursor": 0}, compact=True)   # old shape: "" = miss for good
    made, searched = [], []

    class FakeYT:
        def search(self, q, filter=None, limit=None):
            searched.append(q); return []
        def get_artist(self, bid):
            return {"singles": {"results": [{"title": "Candle Flame", "year": str(TODAY.year), "browseId": "MPREb_x", "thumbnails": []}]}, "albums": {"results": []}}

    def fake_client(cfg):
        made.append(cfg["youtube_music"]["region"]); return FakeYT()
    monkeypatch.setattr(yta, "ytmusic", fake_client)

    cfg = _cfg(); cfg["sources"]["ytmusic_artists"]["kinds"] = ["direct"]
    out = yta.fetch(cfg, PROFILE, None)
    assert made == ["US"]                                                   # the same region-pinned constructor resolve uses
    assert [(i.artist, i.title) for i in out] == [("Jungle", "Candle Flame")] and searched == []
    stored = util.read_json(yta.CACHE, {})
    assert stored["v"] == yta.CACHE_VERSION and stored["ids"]["jungle"] == "UCjungle" and stored["ids"]["roosevelt"] == {"miss": TODAY.isoformat()}
    stored["ids"]["roosevelt"] = {"miss": (TODAY - timedelta(days=45)).isoformat()}
    util.write_json(yta.CACHE, stored, compact=True)
    yta.fetch(cfg, PROFILE, None)
    assert searched == ["Roosevelt"]


# ---------------------------------------------------------------- resolve: version markers


def test_resolve_rejects_other_versions_of_the_song():
    from discovery.resolve import _pick, version_mismatch

    assert version_mismatch("Keep Moving", "Keep Moving (Live)") and version_mismatch("Keep Moving", "Keep Moving - Acoustic")
    assert version_mismatch("Keep Moving", "Keep Moving (Sped Up)") and version_mismatch("Keep Moving", "Keep Moving [Karaoke Version]")
    assert version_mismatch("Keep Moving", "Keep Moving (Instrumental)") and version_mismatch("Keep Moving", "Keep Moving (Demo)")
    assert version_mismatch("Keep Moving", "Keep Moving", "Live at Wembley") and version_mismatch("Keep Moving", "Keep Moving", "MTV Unplugged")
    assert version_mismatch("Keep Moving", "Keep Moving (Roosevelt Remix)") and version_mismatch("Keep Moving", "Keep Moving (Extended Mix)")
    assert not version_mismatch("Keep Moving (Roosevelt Remix)", "Keep Moving (Roosevelt Remix)", "Keep Moving (Remixes)")   # the item is the remix
    assert not version_mismatch("Keep Moving", "Keep Moving (Radio Edit)") and not version_mismatch("Keep Moving", "Keep Moving (Original Mix)")
    assert not version_mismatch("Keep Moving", "Keep Moving (2016 Remaster)") and not version_mismatch("Keep Moving", "Keep Moving", "Deluxe Version")
    assert not version_mismatch("Live Forever", "Live Forever", "Live Forever") and not version_mismatch("Keep Moving", "Keep Moving", "Long Live the Kings")
    assert not version_mismatch("Keep Moving (Live at KEXP)", "Keep Moving (Live)")

    res = [
        {"resultType": "song", "title": "Keep Moving (Live)", "artists": [{"name": "Jungle"}], "videoId": "live", "videoType": "MUSIC_VIDEO_TYPE_ATV"},
        {"resultType": "song", "title": "Keep Moving", "artists": [{"name": "Jungle"}], "videoId": "acoustic", "album": {"name": "Acoustic Sessions"}},
        {"resultType": "song", "title": "Keep Moving (Sped Up)", "artists": [{"name": "Jungle"}], "videoId": "sped"},
        {"resultType": "song", "title": "Keep Moving", "artists": [{"name": "Jungle"}], "videoId": "studio", "videoType": "MUSIC_VIDEO_TYPE_UGC"},
    ]
    assert _pick(res, "Jungle", "Keep Moving")["videoId"] == "studio"        # the live / acoustic / sped-up takes never win, whatever their score
    assert _pick(res[:3], "Jungle", "Keep Moving") is None
    assert _pick(res, "Jungle", "Keep Moving (Live)")["videoId"] == "live"    # a live item may take the live recording


# ---------------------------------------------------------------- Http: Retry-After, throttle, conditional GET


class Resp:
    def __init__(self, status, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}

    def json(self):
        import json
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code), response=self)


def test_retry_after_is_parsed_robustly(monkeypatch):
    assert util.parse_retry_after("7", 2.0) == 7.0 and util.parse_retry_after(" 3 ", 2.0) == 3.0
    soon = (util.utcnow() + timedelta(seconds=60)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert 55 <= util.parse_retry_after(soon, 2.0) <= 60
    assert util.parse_retry_after("Thu, 01 Jan 2000 00:00:00 GMT", 2.0) == 0.0     # a date in the past: no wait
    assert util.parse_retry_after("soon-ish", 2.0) == 2.0 and util.parse_retry_after(None, 2.0) == 2.0 and util.parse_retry_after("", 2.0) == 2.0
    assert util.parse_retry_after(object(), 2.0) == 2.0

    h = util.Http("t")
    slept, answers = [], [Resp(429, headers={"Retry-After": "not a number, not a date"}), Resp(503, headers={"Retry-After": soon}), Resp(200, '{"ok": 1}')]
    monkeypatch.setattr(h.session, "request", lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(util.time, "sleep", lambda s: slept.append(s))
    assert h.get("https://x.test/a", cache=False) == {"ok": 1}
    waits = [s for s in slept if s >= 1]                                   # the throttle's sub-second sleeps aside
    assert waits[0] == 2.0 and 30 >= waits[1] >= 29 and len(waits) == 2   # the backoff for the unreadable header; the date, capped at 30s


def test_a_zero_retry_after_never_defeats_the_backoff(monkeypatch):
    """MusicBrainz answers 503 with Retry-After: 0 when it is over its rate limit. Honouring that literally slept
    for nothing and burned all three retries inside a second, so the lookup failed instead of waiting it out."""
    h = util.Http("t")
    answers = [Resp(503, headers={"Retry-After": "0"}), Resp(503, headers={"Retry-After": "Thu, 01 Jan 2000 00:00:00 GMT"}), Resp(200, '{"ok": 1}')]
    slept = []
    monkeypatch.setattr(h.session, "request", lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(util.time, "sleep", lambda s: slept.append(s))
    assert h.get("https://mb.test/ws/2/artist/", cache=False) == {"ok": 1}
    assert [s for s in slept if s >= 1] == [2.0, 4.0]      # the exponential backoff is the floor, never the stated 0
    # …and a host that refused for rate gets more room between its requests for the rest of the run
    assert h.min_interval["mb.test"] == 0.22               # 0.1 → 0.15 → 0.22, once per 503
    for _ in range(20):
        h._slow_down("musicbrainz.org")
    assert h.min_interval["musicbrainz.org"] == util.RATE_LIMIT_MAX_INTERVAL   # never further than the cap

    # a 500 is not a rate limit: it backs off but leaves the host's spacing alone
    h2 = util.Http("t")
    answers2 = [Resp(500), Resp(200, '{"ok": 1}')]
    monkeypatch.setattr(h2.session, "request", lambda *a, **k: answers2.pop(0))
    assert h2.get("https://mb.test/x", cache=False) == {"ok": 1} and "mb.test" not in h2.min_interval


def test_throttle_sleeps_outside_the_lock(monkeypatch):
    h = util.Http("t")
    h.min_interval["x.test"] = 0.05
    seen = []

    def fake_sleep(s):
        seen.append((s, h._lock.locked()))
    monkeypatch.setattr(util.time, "sleep", fake_sleep)
    h._throttle("x.test"); h._throttle("x.test")
    assert seen and all(not locked for _, locked in seen) and seen[0][0] > 0
    # slots are handed out in order even across threads: the second caller waits roughly one interval longer
    h2 = util.Http("t2"); h2.min_interval["y.test"] = 0.02
    waits = []
    monkeypatch.setattr(util.time, "sleep", lambda s: waits.append(s))
    ts = [threading.Thread(target=h2._throttle, args=("y.test",)) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(waits) == 2 and max(waits) > min(waits)


def test_conditional_get_serves_the_stored_body_on_304(sandbox, monkeypatch):
    h = util.Http("t")
    sent, answers = [], [Resp(200, "<rss>v1</rss>", {"ETag": '"e1"', "Last-Modified": "Mon, 01 Sep 2026 00:00:00 GMT"}), Resp(304), Resp(200, "<rss>v2</rss>", {"ETag": '"e2"'})]

    def request(method, url, params=None, json=None, headers=None, timeout=None):
        sent.append(dict(headers or {})); return answers.pop(0)
    monkeypatch.setattr(h.session, "request", request)
    url = "https://blog.test/feed"
    assert h.get(url, as_json=False, cache=False, conditional=True) == "<rss>v1</rss>" and "If-None-Match" not in sent[0]
    assert h.get(url, as_json=False, cache=False, conditional=True) == "<rss>v1</rss>"      # 304: the stored text comes back
    assert sent[1]["If-None-Match"] == '"e1"' and sent[1]["If-Modified-Since"] == "Mon, 01 Sep 2026 00:00:00 GMT"
    assert h.get(url, as_json=False, cache=False, conditional=True) == "<rss>v2</rss>"      # a real change replaces it
    h.save()
    stored = util.read_json(h.etag_path, {})
    assert stored["v"] == util.ETAG_VERSION and stored[url]["etag"] == '"e2"' and stored[url]["body"] == "<rss>v2</rss>"
    # a fresh Http (next run) picks the validators up from disk; a body over the cap is not kept
    h2 = util.Http("t"); sent.clear()
    answers[:] = [Resp(304), Resp(200, "x" * (util.ETAG_BODY_MAX + 1), {"ETag": '"big"'})]
    monkeypatch.setattr(h2.session, "request", request)
    assert h2.get(url, as_json=False, cache=False, conditional=True) == "<rss>v2</rss>" and sent[0]["If-None-Match"] == '"e2"'
    h2.get(url, as_json=False, cache=False, conditional=True); h2.save()
    assert url not in util.read_json(h2.etag_path, {})
    # without `conditional` nothing changes: no validators are sent, and a 304 is whatever the server sent (an empty body)
    h3 = util.Http("t"); answers[:] = [Resp(304)]; sent.clear()
    monkeypatch.setattr(h3.session, "request", request)
    assert h3.get(url, as_json=False, cache=False) == "" and "If-None-Match" not in sent[0]


# ---------------------------------------------------------------- rss / youtube channels: parallel, ordered, conditional


def test_rss_and_channel_feeds_fetch_in_parallel_but_keep_order(monkeypatch):
    from discovery.sources import HEALTH, rss, youtube_channels

    def feed(artist, song, n):
        return f"""<?xml version="1.0"?><rss><channel><title>t</title><item><title>{artist} – "{song}"</title><link>https://blog/{n}</link>
                   <pubDate>{TODAY.strftime("%a, %d %b %Y 10:00:00 GMT")}</pubDate></item></channel></rss>"""

    class SlowHttp:
        def __init__(self): self.calls, self.lock = [], threading.Lock()
        def get(self, url, **kw):
            assert kw.get("conditional") is True and kw.get("cache") is False
            n = int(url.rstrip("/").split("/")[-1][-1])
            time.sleep(0.05 * (3 - n))                                    # the first feed answers last
            with self.lock:
                self.calls.append(url)
            if "videos.xml" in url:
                return f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xt/schemas/2015">
                  <entry><yt:videoId>vid0000000{n}</yt:videoId><title>Jungle - Song {n}</title><published>{TODAY.isoformat()}T10:00:00+00:00</published></entry></feed>"""
            return feed("Jungle", f"Song {n}", n)

    cfg = _cfg()
    cfg["sources"]["rss"]["feeds"] = [{"name": f"Blog {n}", "url": f"https://blog{n}.test/feed{n}"} for n in (1, 2, 3)]
    http = SlowHttp()
    out = rss.fetch(cfg, PROFILE, http)
    assert [i.title for i in out] == ["Song 1", "Song 2", "Song 3"] and http.calls[0].endswith("feed3")   # answered out of order, emitted in order
    assert all(HEALTH[f"Blog {n}"]["kept"] == 1 for n in (1, 2, 3))

    cfg["sources"]["youtube_channels"]["channels"] = [{"name": f"Ch {n}", "channel": f"UC{'x' * 20}{n}"} for n in (1, 2, 3)]
    out = youtube_channels.fetch(cfg, PROFILE, SlowHttp())
    assert [i.title for i in out] == ["Song 1", "Song 2", "Song 3"] and [i.sources for i in out] == [["youtube:Ch 1"], ["youtube:Ch 2"], ["youtube:Ch 3"]]
    assert HEALTH["youtube:Ch 2"] == {"ok": True, "entries": 1, "kept": 1, "error": None} and "yt:Ch 2" not in HEALTH
    assert util.read_json(youtube_channels.CACHE, {}) == {"v": youtube_channels.CACHE_VERSION}


# ---------------------------------------------------------------- KEXP paging


def test_kexp_pages_back_to_the_last_cursor(sandbox):
    from discovery.sources import HEALTH, radio

    def play(n, hours_ago, artist="Nobody", rd=None):
        when = (util.utcnow() - timedelta(hours=hours_ago)).isoformat()
        return {"id": n, "artist": artist, "song": f"Song {n}", "album": "LP", "airdate": when, "release_date": rd}

    pages = {
        radio.KEXP_PLAYS: {"next": radio.KEXP_PLAYS + "?offset=200", "results": [play(1, 1, "Jungle"), play(2, 2, rd=TODAY.isoformat()), play(3, 3)]},
        radio.KEXP_PLAYS + "?offset=200": {"next": radio.KEXP_PLAYS + "?offset=400", "results": [play(4, 4, "Roosevelt"), play(5, 5, rd="1999-01-01")]},
        radio.KEXP_PLAYS + "?offset=400": {"next": None, "results": [play(6, 6, "Jungle")]},
    }
    http = Recorder(lambda url, kw: pages[url])
    cfg = _cfg(); cfg["sources"]["radio"]["somafm"] = []; cfg["sources"]["radio"]["pages"] = 2
    out = radio.fetch(cfg, PROFILE, http)
    assert [i.title for i in out] == ["Song 1", "Song 2", "Song 4"]              # profile artists or recent releases; page 3 is beyond the cap
    first = http.calls[0][1]["params"]
    assert first["limit"] == 200 and first["exclude_airbreaks"] == "true" and "airdate_after" in first and http.calls[0][1]["cache"] is False
    assert http.calls[1][0].endswith("offset=200") and http.calls[1][1].get("params") is None and len(http.calls) == 2
    assert HEALTH["radio:KEXP"] == {"ok": True, "entries": 5, "kept": 3, "error": None}
    song1, song2 = out[0], out[1]
    an_hour_ago = (util.utcnow() - timedelta(hours=1)).date()   # the airdate's own day, which is yesterday just after midnight UTC
    assert song1.date_kind == "sighting" and song1.release_date == an_hour_ago and song2.date_kind == "release"
    cursor = util.read_json(radio.kexp_cache_path(), {})
    assert cursor["v"] == radio.KEXP_CACHE_VERSION and cursor["cursor"] == pages[radio.KEXP_PLAYS]["results"][0]["airdate"]

    # next run: asks for plays after the stored cursor, and keeps the cursor when nothing new aired
    http2 = Recorder(lambda url, kw: {"next": None, "results": []})
    assert radio.fetch(cfg, PROFILE, http2) == []
    assert http2.calls[0][1]["params"]["airdate_after"] == cursor["cursor"] and len(http2.calls) == 1
    assert util.read_json(radio.kexp_cache_path(), {})["cursor"] == cursor["cursor"]


# ---------------------------------------------------------------- new sources


def test_apple_music_charts(sandbox):
    from discovery.sources import HEALTH, apple_music

    def route(url, kw):
        assert "/us/music/" in url and ("most-recent-albums/100/albums.json" in url or "most-played/100/albums.json" in url)
        return {"feed": {"results": [
            {"artistName": "Jungle", "name": "Volcano II", "releaseDate": TODAY.isoformat(), "artworkUrl100": "https://a/100x100bb.jpg", "url": "https://music.apple.com/us/album/1", "genres": [{"name": "Music"}, {"name": "Dance"}], "id": "1"},
            {"artistName": "Some Popstar", "name": "Pop LP", "releaseDate": TODAY.isoformat(), "artworkUrl100": "https://a/100x100bb.jpg", "url": "https://music.apple.com/us/album/2", "genres": [{"name": "Pop"}], "id": "2"},
            {"artistName": "Metal Band", "name": "Skull", "releaseDate": TODAY.isoformat(), "url": "https://music.apple.com/us/album/3", "genres": [{"name": "Metal"}], "id": "3"},
            {"artistName": "Old Popstar", "name": "Old LP", "releaseDate": (TODAY - timedelta(days=60)).isoformat(), "url": "https://music.apple.com/us/album/4", "genres": [{"name": "Pop"}], "id": "4"},
        ]}}

    both = _cfg(); both["sources"]["apple_music"]["feeds"] = ["most-recent", "most-played"]
    assert _cfg()["sources"]["apple_music"]["feeds"] == ["most-played"]   # most-recent-albums 404s; the config ships without it
    out = apple_music.fetch(both, PROFILE, Recorder(route))
    got = {(i.artist, i.title, tuple(i.sources)) for i in out}
    assert got == {("Jungle", "Volcano II", ("apple:most-recent",)), ("Some Popstar", "Pop LP", ("apple:most-recent",)),
                   ("Jungle", "Volcano II", ("apple:most-played",)), ("Some Popstar", "Pop LP", ("apple:most-played",))}
    j = next(i for i in out if i.artist == "Jungle")
    assert j.kind == "release" and j.artwork == "https://a/600x600bb.jpg" and j.links == {"apple music": "https://music.apple.com/us/album/1"}
    assert j.tags == ["dance"] and j.release_date == TODAY and not j.editorial
    assert HEALTH["apple:most-played"] == {"ok": True, "entries": 4, "kept": 2, "error": None}
    cfg = _cfg(); cfg["sources"]["apple_music"]["feeds"] = ["most-played"]; cfg["sources"]["apple_music"]["genres"] = ["Metal"]
    assert {i.artist for i in apple_music.fetch(cfg, PROFILE, Recorder(route))} == {"Jungle", "Metal Band"}


def test_musicbrainz_artists_rotates_and_shapes_release_groups(sandbox):
    from discovery.sources import musicbrainz_artists as mba

    def route(url, kw):
        q = kw["params"]["query"]
        assert url == mba.MB_SEARCH and kw["params"]["fmt"] == "json" and kw["params"]["limit"] == 40
        assert q.startswith("arid:m-") and f"TO {TODAY.isoformat()}]" in q
        if "m-jungle" in q:
            return {"release-groups": [
                {"id": "rg1", "title": "Candle Flame", "primary-type": "Single", "first-release-date": TODAY.isoformat(),
                 "artist-credit": [{"name": "Jungle", "artist": {"id": "m-jungle", "name": "Jungle"}}], "tags": [{"name": "Nu-Disco"}]},
                {"id": "rg2", "title": "Live in Paris", "primary-type": "Album", "secondary-types": ["Live"], "first-release-date": TODAY.isoformat(), "artist-credit": []},
            ]}
        return {"release-groups": []}

    cfg = _cfg(); cfg["sources"]["musicbrainz_artists"]["top_artists"] = 1
    cfg["sources"]["musicbrainz_artists"]["kinds"] = ["direct"]; cfg["backfill"] = {"years": 0}
    http = Recorder(route)
    out = mba.fetch(cfg, PROFILE, http)                                   # only direct artists with an MBID: Jungle, Roosevelt
    assert len(out) == 1 and out[0].artist == "Jungle" and out[0].kind == "release" and out[0].release_type == "Single"
    assert out[0].release_date == TODAY and out[0].artist_mbids == ["m-jungle"] and out[0].sources == ["musicbrainz:artists"]
    assert out[0].links == {"musicbrainz": "https://musicbrainz.org/release-group/rg1"} and out[0].tags == ["nu disco"]
    assert util.read_json(mba.cache_path(), {}) == {"v": mba.CACHE_VERSION, "cursor": 1}
    assert mba.fetch(cfg, PROFILE, http) == [] and "m-roosevelt" in http.calls[-1][1]["params"]["query"]   # the pool rotates
    assert util.read_json(mba.cache_path(), {})["cursor"] == 0
    since = (TODAY - timedelta(days=60)).isoformat()
    assert f"firstreleasedate:[{since} TO" in http.calls[0][1]["params"]["query"]                          # its own 60-day window
    # with backfill on the window opens to the backfill years, and every configured kind with an MBID joins the pool
    cfg["backfill"] = {"years": 3}; cfg["sources"]["musicbrainz_artists"]["kinds"] = ["direct", "similar", "genre"]
    http2 = Recorder(route)
    for _ in range(4):
        mba.fetch(cfg, PROFILE, http2)
    asked = {c[1]["params"]["query"].split()[0] for c in http2.calls}
    assert asked == {"arid:m-jungle", "arid:m-roosevelt", "arid:m-parcels", "arid:m-tops"}
    assert f"firstreleasedate:[{date(TODAY.year - 3, 1, 1).isoformat()} TO" in http2.calls[0][1]["params"]["query"]


def test_nts_tracklists(sandbox):
    from discovery.sources import HEALTH, nts

    aired = (TODAY - timedelta(days=2)).isoformat()

    def route(url, kw):
        if url.endswith("/shows/moxie/episodes"):
            assert kw["params"] == {"offset": 0, "limit": 2}
            return {"results": [
                {"episode_alias": "moxie-1st-september-2026", "name": "Moxie w/ Jungle", "broadcast": f"{aired}T13:00:00Z",
                 "links": [{"rel": "self", "href": "https://www.nts.live/api/v2/shows/moxie/episodes/moxie-1st-september-2026"}]},
                {"episode_alias": "moxie-old", "broadcast": "2020-01-01T13:00:00Z", "tracklist": [{"artist": "Jungle", "title": "Old Play"}]},
            ]}
        if url.endswith("/episodes/moxie-1st-september-2026"):
            return {"tracklist": [{"artist": "Jungle", "title": "Keep Moving"}, {"artist": "Nobody", "title": "x"}, {"artist": "Roosevelt & Jungle", "title": "Duet"}, {"artist": "Jungle", "title": "Keep Moving"}]}
        if url.endswith("/shows/bullion/episodes"):
            return {"results": [{"episode_alias": "b1", "broadcast": f"{aired}T10:00:00Z", "tracklist": [{"artist": "Roosevelt", "title": "Lovers"}]}]}
        raise RuntimeError("down")

    cfg = _cfg(); cfg["sources"]["nts"]["shows"] = ["moxie", "bullion", "gone"]
    out = nts.fetch(cfg, PROFILE, Recorder(route))
    assert [(i.artist, i.title, i.sources[0]) for i in out] == [("Jungle", "Keep Moving", "radio:NTS moxie"), ("Roosevelt & Jungle", "Duet", "radio:NTS moxie"), ("Roosevelt", "Lovers", "radio:NTS bullion")]
    k = out[0]
    assert k.editorial and k.date_kind == "sighting" and k.release_date == TODAY - timedelta(days=2) and k.blurb == "Moxie w/ Jungle"
    assert k.links == {"nts": "https://www.nts.live/shows/moxie/episodes/moxie-1st-september-2026"}
    assert HEALTH["radio:NTS moxie"] == {"ok": True, "entries": 4, "kept": 2, "error": None}
    assert HEALTH["radio:NTS gone"]["ok"] is False and "down" in HEALTH["radio:NTS gone"]["error"]


def test_difm_track_history(sandbox):
    from discovery.sources import HEALTH, difm

    started = int(datetime.combine(TODAY - timedelta(days=1), datetime.min.time(), tzinfo=UTC).timestamp()) + 3600

    def route(url, kw):
        if url == difm.CHANNELS:
            assert kw["cache"] is True
            return [{"id": 12, "key": "indiedance", "name": "Indie Dance"}, {"id": 34, "key": "nudisco", "name": "Nu Disco"}, {"id": 56, "key": "electropop", "name": "Electropop"}]
        if url == difm.HISTORY.format(id=12):
            assert kw["cache"] is False
            return [
                {"type": "track", "display_artist": "Jungle", "display_title": "Keep Moving", "started": started},
                {"type": "ad", "track": "Advertisement", "started": started},
                {"type": "track", "track": "Roosevelt - Lovers", "started": started},              # the older single-field shape
                {"type": "track", "artist": {"name": "Nobody"}, "title": "x", "started": started},
                {"type": "track", "display_artist": "Jungle", "display_title": "Keep Moving", "started": started - 60},   # a repeat
            ]
        if url == difm.HISTORY.format(id=34):
            raise RuntimeError("down")
        raise AssertionError(url)

    cfg = _cfg(); cfg["sources"]["difm"]["channels"] = ["indiedance", "nudisco", "nosuch"]
    out = difm.fetch(cfg, PROFILE, Recorder(route))
    assert [(i.artist, i.title, i.sources[0]) for i in out] == [("Jungle", "Keep Moving", "radio:DI.FM indiedance"), ("Roosevelt", "Lovers", "radio:DI.FM indiedance")]
    k = out[0]
    assert k.editorial and k.date_kind == "sighting" and k.release_date == TODAY - timedelta(days=1) and k.links == {"di.fm": "https://www.di.fm/indiedance"}
    assert HEALTH["radio:DI.FM indiedance"] == {"ok": True, "entries": 3, "kept": 2, "error": None}   # songs, not plays: the repeat is one
    assert HEALTH["radio:DI.FM nudisco"]["ok"] is False and "down" in HEALTH["radio:DI.FM nudisco"]["error"]
    assert HEALTH["radio:DI.FM nosuch"]["ok"] is False and "nosuch" in HEALTH["radio:DI.FM nosuch"]["error"]


def test_difm_channel_list_down_fails_every_channel(sandbox):
    from discovery.sources import HEALTH, difm

    def route(url, kw):
        raise RuntimeError("offline")

    cfg = _cfg(); cfg["sources"]["difm"]["channels"] = ["indiedance", "nudisco"]
    assert difm.fetch(cfg, PROFILE, Recorder(route)) == []
    assert HEALTH["radio:DI.FM indiedance"]["ok"] is False and HEALTH["radio:DI.FM nudisco"]["ok"] is False


def test_mixcloud_tracklists(sandbox):
    from discovery.sources import HEALTH, mixcloud

    fresh = (TODAY - timedelta(days=3)).isoformat()

    def route(url, kw):
        if url == "https://api.mixcloud.com/bisradio/cloudcasts/":
            assert kw["params"] == {"limit": 3}
            return {"data": [
                {"key": "/bisradio/bis-1200/", "url": "https://www.mixcloud.com/bisradio/bis-1200/", "name": "Beats In Space #1200 with Jungle", "created_time": f"{fresh}T04:00:00Z"},
                {"key": "/bisradio/bis-1199/", "url": "https://www.mixcloud.com/bisradio/bis-1199/", "name": "BIS #1199", "created_time": f"{fresh}T03:00:00Z",
                 "sections": [{"section_type": "track", "track": {"name": "Lovers", "artist": {"name": "Roosevelt"}}}, {"section_type": "chapter", "chapter": "Part 2"}]},
                {"key": "/bisradio/bis-old/", "created_time": "2020-01-01T00:00:00Z", "sections": [{"section_type": "track", "track": {"name": "Old", "artist": {"name": "Jungle"}}}]},
            ]}
        if url == "https://api.mixcloud.com/bisradio/bis-1200/":
            return {"sections": [], "description": "Tracklist:\n01. Jungle - Keep Moving (Caiola)\n02. Nobody - Whatever\nhttps://beatsinspace.net/playlists/1200/\nRoosevelt & Jungle – Duet\nThanks for listening!"}
        if url == "https://api.mixcloud.com/gone/cloudcasts/":
            raise RuntimeError("down")
        raise AssertionError(url)

    cfg = _cfg(); cfg["sources"]["mixcloud"]["shows"] = [{"name": "Beats In Space", "user": "bisradio"}, "gone"]
    out = mixcloud.fetch(cfg, PROFILE, Recorder(route))
    assert [(i.artist, i.title, i.sources[0]) for i in out] == [("Jungle", "Keep Moving (Caiola)", "radio:Beats In Space"), ("Roosevelt & Jungle", "Duet", "radio:Beats In Space"), ("Roosevelt", "Lovers", "radio:Beats In Space")]
    k = out[0]
    assert k.editorial and k.date_kind == "sighting" and k.release_date == TODAY - timedelta(days=3) and k.blurb == "Beats In Space #1200 with Jungle"
    assert k.links == {"mixcloud": "https://www.mixcloud.com/bisradio/bis-1200/"}
    assert HEALTH["radio:Beats In Space"] == {"ok": True, "entries": 4, "kept": 3, "error": None}
    assert HEALTH["radio:gone"]["ok"] is False and "down" in HEALTH["radio:gone"]["error"]


def test_mixcloud_description_lines():
    from discovery.sources.mixcloud import description_tracks

    text = "Beats In Space 1200\n1. Jungle - Keep Moving\n2) Roosevelt – Lovers [Extended]\n- Parcels — Free\n[12:30] TOPS - Petals\nsee https://beatsinspace.net/playlists/1200/ - all of it\nmail me@example.com - now\nJust a sentence with no dash\nTracklist -\n"
    assert description_tracks(text) == [("Jungle", "Keep Moving"), ("Roosevelt", "Lovers [Extended]"), ("Parcels", "Free"), ("TOPS", "Petals")]
    assert description_tracks(None) == []


def test_reddit_link_posts(sandbox):
    from discovery.sources import HEALTH, reddit

    now = util.utcnow().timestamp()
    posts = [
        {"title": "Jungle - Keep Moving [Nu-Disco / Funk] (2026)", "url": "https://youtu.be/abc123def45", "score": 40, "created_utc": now - 3600, "permalink": "/r/indieheads/comments/1/x/"},
        {"title": "Roosevelt -- Lovers [Synthpop]", "url": "https://www.youtube.com/watch?v=zzz123def45&list=PL1", "score": 5, "created_utc": now - 7200, "permalink": "/r/indieheads/comments/2/x/"},
        {"title": "Parcels - Free [Indie Pop] (2025)", "url": "https://parcels.bandcamp.com/track/free", "score": 9, "created_utc": now, "permalink": "/r/indieheads/comments/3/x/"},
        {"title": "Someone - Low Score [Pop]", "url": "https://youtu.be/lowsc0re123", "score": 2, "created_utc": now},
        {"title": "Someone - Article [Pop]", "url": "https://pitchfork.com/reviews/x", "score": 50, "created_utc": now},
        {"title": "What are you listening to this week?", "url": "https://www.reddit.com/r/indieheads/comments/9/x/", "is_self": True, "score": 300, "created_utc": now},
        {"title": "Old Act - Old Song [Pop]", "url": "https://open.spotify.com/track/1", "score": 99, "created_utc": now - 30 * 86400},
        {"title": "No dash in this title at all", "url": "https://soundcloud.com/x/y", "score": 99, "created_utc": now},
    ]

    def route(url, kw):
        assert url == "https://www.reddit.com/r/indieheads/new.json" and kw["params"] == {"limit": 100} and kw["cache"] is False
        assert kw["headers"]["User-Agent"] == "chrisrohn-new-music/1.0 (+https://chrisrohn.com)"
        return {"data": {"children": [{"kind": "t3", "data": p} for p in posts]}}

    cfg = _cfg(); cfg["sources"]["reddit"]["subreddits"] = ["indieheads"]
    out = reddit.fetch(cfg, PROFILE, Recorder(route))
    assert [(i.artist, i.title) for i in out] == [("Jungle", "Keep Moving"), ("Roosevelt", "Lovers"), ("Parcels", "Free")]
    j, r, p = out
    posted = datetime.fromtimestamp(now - 3600, tz=UTC).date()   # the post's own day, which is yesterday just after midnight UTC
    assert j.stated_year == 2026 and j.tags == ["nu-disco", "funk"] and j.youtube is None and j.date_kind == "sighting" and j.release_date == posted
    assert j.links == {"youtube": "https://www.youtube.com/watch?v=abc123def45", "reddit": "https://www.reddit.com/r/indieheads/comments/1/x/"}
    assert j.sources == ["reddit:indieheads"] and not j.editorial and "40 points" in j.blurb
    assert r.links["youtube"] == "https://www.youtube.com/watch?v=zzz123def45" and r.stated_year is None and r.tags == ["synthpop"]
    assert p.links["bandcamp"] == "https://parcels.bandcamp.com/track/free" and p.stated_year == 2025
    assert HEALTH["reddit:indieheads"] == {"ok": True, "entries": 8, "kept": 3, "error": None}
    assert reddit.split_title("Artist - Song (2019) [Dream Pop]") == ("Artist - Song", 2019, ["dream pop"])
    assert reddit.link_family("https://www.youtube.com/watch?v=not-an-id") is None and reddit.link_family("javascript:x") is None


def test_bandcamp_slices(sandbox):
    from discovery.sources import bandcamp

    def item(url, title):
        return {"item_url": url, "band_name": "Glow Unit", "title": title, "item_type": "a", "release_date": TODAY.isoformat(), "track_count": 4}

    def route(url, kw):
        body = kw["json_body"]
        assert url == bandcamp.DISCOVER_URL and body["tag_norm_names"] == ["nu-disco"]
        if body["slice"] == "new":
            return {"results": [item("https://x.bandcamp.com/album/a", "A"), item("https://x.bandcamp.com/album/b", "B")]}
        assert body["slice"] == "top"
        return {"results": [item("https://x.bandcamp.com/album/b", "B"), item("https://x.bandcamp.com/album/c", "C")]}

    cfg = _cfg(); cfg["sources"]["bandcamp"]["tags"] = ["nu-disco"]
    http = Recorder(route)
    out = bandcamp.fetch(cfg, PROFILE, http)
    assert [(i.title, i.sources, i.editorial) for i in out] == [("A", ["bandcamp"], False), ("B", ["bandcamp"], False), ("C", ["bandcamp:top"], True)]
    assert [c[1]["json_body"]["slice"] for c in http.calls] == ["new", "top"]
    cfg["sources"]["bandcamp"]["slices"] = ["top"]
    assert [i.title for i in bandcamp.fetch(cfg, PROFILE, Recorder(route))] == ["B", "C"]


def test_the_source_phase_stops_at_its_budget_and_keeps_an_honest_cursor(sandbox, monkeypatch):
    """A slow catalogue day must not run the daily job into its timeout: whatever a run does not reach keeps its
    place in the rotation and is simply the next run's work."""
    from discovery.sources import HEALTH, run_sources
    from discovery.sources import musicbrainz_artists as mba

    cfg = _cfg(); cfg["sources"]["musicbrainz_artists"]["top_artists"] = 3
    cfg["sources"]["musicbrainz_artists"]["kinds"] = ["direct", "similar", "genre"]
    spent = util.Deadline(None); spent.until = time.monotonic() - 1        # a budget that is already gone

    # one artist is checked, then the budget runs out: the cursor moves by one, not by the whole batch
    asked = []

    def route(url, kw):
        asked.append(kw["params"]["query"])
        spent.until = time.monotonic() - 1
        return {"release-groups": []}

    http = Recorder(route); http.deadline = None
    mba.fetch(cfg, PROFILE, http)
    assert len(asked) == 3 and util.read_json(mba.cache_path(), {})["cursor"] == 3   # no budget: the whole batch

    util.write_json(mba.cache_path(), {"v": mba.CACHE_VERSION, "cursor": 0}, compact=True)
    asked.clear()
    http2 = Recorder(route); http2.deadline = util.Deadline(60.0)
    def route2(url, kw):
        asked.append(kw["params"]["query"])
        http2.deadline.until = time.monotonic() - 1     # the first lookup spends the budget
        return {"release-groups": []}
    http2.route = route2
    mba.fetch(cfg, PROFILE, http2)
    assert len(asked) == 1 and util.read_json(mba.cache_path(), {})["cursor"] == 1   # one checked, one step taken

    # run_sources hands the budget to every source and skips the ones it can no longer afford, saying so in health
    HEALTH.clear()
    got = run_sources(cfg, PROFILE, Recorder(lambda url, kw: {}), spent)
    assert got == [] and HEALTH["musicbrainz_artists"]["ok"] is False
    assert "time budget" in HEALTH["musicbrainz_artists"]["error"]


def test_new_sources_are_registered_and_enabled():
    from discovery.sources import PER_FEED_HEALTH, SOURCE_MODULES

    cfg = _cfg()
    # no source watches record labels any more: the feed follows artists and the genres they sit in
    assert "musicbrainz_labels" not in SOURCE_MODULES and "musicbrainz_labels" not in cfg["sources"]
    assert not (ROOT / "discovery" / "sources" / "labels.py").exists()
    for key in ("apple_music", "musicbrainz_artists", "nts", "reddit", "difm", "mixcloud"):
        assert key in SOURCE_MODULES and cfg["sources"][key]["enabled"] is True
        assert callable(__import__(f"discovery.sources.{SOURCE_MODULES[key]}", fromlist=["fetch"]).fetch)
    assert {"nts", "reddit", "apple_music", "difm", "mixcloud"} <= PER_FEED_HEALTH
    assert Item(artist="a", title="b").youtube is None
