"""Offline tests for what decides how good a day is: the keep model (discovery/model.py), the day's bar and long
shots (build.quality_day), Last.fm refusing its key (profile.LastFm, the snapshot, the catalog's guard), the pool of
the new-act source and the hourly spin log of the radio channels (discovery/spins.py)."""
from __future__ import annotations

import random
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from discovery import model, util  # noqa: E402
from discovery.models import Item  # noqa: E402

DAY_MS = 86_400_000


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Redirect all on-disk state into a temp dir."""
    monkeypatch.setattr(util, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(util, "CACHE_DIR", tmp_path / "data" / "cache")
    monkeypatch.setattr(util, "SITE_DIR", tmp_path / "site")
    monkeypatch.setattr(util, "SITE_DATA_DIR", tmp_path / "site" / "data")
    import discovery.profile as profile

    monkeypatch.setattr(profile, "PROFILE_PATH", tmp_path / "data" / "profile.json")
    monkeypatch.setattr(profile, "ARTIST_CACHE_PATH", tmp_path / "data" / "cache" / "artists.json")
    monkeypatch.setattr(profile, "DATA_DIR", tmp_path / "data")
    import discovery.learn as learn
    monkeypatch.setattr(learn, "RATINGS_PATH", tmp_path / "data" / "ratings.json")
    util.ensure_dirs()
    yield tmp_path


def _cfg():
    return util.load_config()


# ---------- the keep model ----------

def test_fit_learns_what_separates_keeps_from_skips_and_auc_orders_pairs():
    rng = random.Random(7)
    rows = []
    for n in range(1200):
        good = rng.random() < 0.4
        kept = rng.random() < (0.7 if good else 0.1)
        rows.append({"x": {"bias": 1.0, "s:good" if good else "s:bad": 1.0, "s:rare": 1.0} if n < 3 else {"bias": 1.0, "s:good" if good else "s:bad": 1.0},
                     "y": int(kept), "at": n * 1000.0})
    w = model.fit(rows, model.DEFAULTS, now_ms=1200 * 1000.0)
    assert w["s:good"] > w["s:bad"] and "s:rare" not in w                       # a source seen three times gets no weight of its own
    p_good, p_bad = model.predict(w, {"bias": 1.0, "s:good": 1.0}), model.predict(w, {"bias": 1.0, "s:bad": 1.0})
    assert 0.55 < p_good < 0.85 and 0.03 < p_bad < 0.2                          # and the chances are the rates, near enough
    assert model.auc([0.9, 0.8, 0.2, 0.1], [1, 1, 0, 0]) == 1.0 and model.auc([0.1, 0.9], [1, 0]) == 0.0
    assert model.auc([0.5, 0.5], [1, 0]) == 0.5 and model.auc([0.3, 0.4], [1, 1]) == 0.5
    cal = model.calibration([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1], bands=2)
    assert cal == [{"n": 2, "said": 0.15, "kept": 0.0}, {"n": 2, "said": 0.85, "kept": 1.0}]


def test_the_station_timeline_only_knows_what_had_been_played_by_then():
    """A card kept in October is played ever after: its plays must not explain the keep they came from."""
    key = model._history_key("Jungle", "Fire")
    old = model._history_key("Jungle", "Busy Earnin'")
    t = model.StationTimeline([["Jungle", "Fire", 40, False], ["Jungle", "Busy Earnin'", 300, False], ["Undated", "Song", 9, False]],
                              {key: [1_700_000_000, 1_700_500_000], old: [1_500_000_000, 1_690_000_000]})
    assert t.act("Jungle", 1_600_000_000_000) == (300, 1)                       # before Fire was first played
    assert t.act("Jungle", 1_800_000_000_000) == (340, 2)
    assert not t.song_played(key, 1_600_000_000_000) and t.song_played(key, 1_800_000_000_000)
    assert t.act("Undated", 1) == (9, 1)                                        # a song the walk has not dated counts as always played
    assert t.act("Nobody", 1_800_000_000_000) == (0, 0)


def test_the_record_and_features_describe_the_act_as_it_stood():
    rec = model.Record()
    for kept in (True, False, False, False):
        rec.add("Jungle", kept)
    up, down, last, streak = rec.of("Jungle")
    assert (up, down, last, streak) == (1, 3, False, 3)
    f = model.features(artist="Jungle", title="Fire (Live)", sources=["deezer", "radio:KEXP"], year=2026, kind="direct", affinity=0.5, key="k", at_ms=1.0,
                       this_year=2026, record=rec, library={"jungle": 4}, kept_since={"jungle": 1}, timeline=model.StationTimeline())
    assert f["a_lastdn"] == 1.0 and f["a_streak"] == pytest.approx(0.3) and "a_new" not in f and "a_lastup" not in f
    assert f["lib"] == pytest.approx(1.3863, abs=1e-3)                          # four in the playlists, one of them kept since: three then
    assert f["hp0"] == 1.0 and f["y_cur"] == 1.0 and f["k:direct"] == 1.0 and f["s:radio:KEXP"] == 1.0 and f["nsrc"] == 2.0 and f["f:live"] == 1.0
    new = model.features(artist="Stranger", title="x", sources=[], year=None, kind=None, affinity=None, key=None, at_ms=1.0, this_year=2026,
                         record=rec, library={}, kept_since={}, timeline=model.StationTimeline())
    assert new["a_new"] == 1.0 and new["lib0"] == 1.0 and new["k:none"] == 1.0 and new["y_none"] == 1.0


def _history_and_ratings(root: Path, n: int, *, score_knows: bool):
    """`n` rated cards over 40 days. Cards from "radio:Good" are kept 75% of the time, the rest 8%. The score the
    history carries either knows it (it is the truth plus noise) or is noise."""
    rng = random.Random(11)
    now = datetime(2026, 12, 4, 12).astimezone()
    days: dict[str, list] = {}
    ratings = {}
    for i in range(n):
        at = now - timedelta(days=40) + timedelta(minutes=i * 40 * 24 * 60 / n)
        good = rng.random() < 0.35
        kept = rng.random() < (0.75 if good else 0.08)
        cid = f"c{i}"
        sc = (5.0 if kept else 1.0) + rng.random() if score_knows else rng.random() * 5
        days.setdefault(at.date().isoformat(), []).append({"id": cid, "a": f"Act {i}", "s": ["radio:Good" if good else "deezer"], "y": 2026, "m": "direct", "af": 0.3, "sc": round(sc, 2)})
        ratings[cid] = {"decision": "up" if kept else "down", "artist": f"Act {i}", "title": f"Song {i}", "at": int(at.timestamp() * 1000)}
    hist = root / "site" / "data" / "history"
    hist.mkdir(parents=True, exist_ok=True)
    for day, items in days.items():
        util.write_json(hist / f"{day}.json", {"items": items})
    return ratings, hist, now


def test_train_ranks_only_when_it_beats_the_score_on_cards_it_has_not_seen(sandbox):
    cfg = _cfg()
    cfg["model"] = {"min_outcomes": 300, "min_keeps": 30}
    ratings, hist, now = _history_and_ratings(sandbox, 900, score_knows=False)
    m = model.train(cfg, {"artists": {}, "saved": {}}, ratings, hist, now=now)
    assert m is not None
    r = m.report
    assert r["outcomes"] == 900 and r["holdout"] == 180 and r["auc"] > 0.7 > r["auc_score"] and r["top_half_keeps"] > r["top_half_keeps_score"]
    assert 0.2 < r["base"] < 0.45 and m.base == r["base"] and len(r["calibration"]) == 5
    assert any(n == "s:radio:Good" for n, _ in r["strongest"])
    good = Item(artist="Someone New", title="A", sources=["radio:Good"], year=2026, match_kind="direct", affinity=0.3)
    plain = Item(artist="Someone Else", title="B", sources=["deezer"], year=2026, match_kind="direct", affinity=0.3)
    assert m.p(good) > 0.5 > 0.2 > m.p(plain)
    assert m.why(good)[0][0] == "s:radio:Good"
    # a score that already knows the answer is left in charge …
    ratings, hist, now = _history_and_ratings(sandbox, 900, score_knows=True)
    assert model.train(cfg, {"artists": {}, "saved": {}}, ratings, hist, now=now) is None
    # … and so is any score while there is too little to learn from, or with the model switched off
    cfg["model"] = {"min_outcomes": 5000}
    assert model.train(cfg, {"artists": {}, "saved": {}}, ratings, hist, now=now) is None
    cfg["model"] = {"enabled": False, "min_outcomes": 300, "min_keeps": 30}
    assert model.train(cfg, {"artists": {}, "saved": {}}, ratings, hist, now=now) is None


# ---------- the day's bar ----------

class StubModel:
    base = 0.25

    def p(self, it, today=None):
        return it.keep_p


def _card(n: int, p: float, **kw) -> Item:
    it = Item(artist=f"Act {n:03d}", title=f"Song {n}", sources=["deezer"], match_kind="direct", **kw)
    it.keep_p = p
    it.score = round(10 * p, 3)
    return it


def test_quality_day_cuts_where_the_keeps_stop_and_keeps_a_few_long_shots():
    from discovery import build

    cfg = _cfg()
    cfg["quality"] = {"floor": 0.6, "min_cards": 10, "long_shots": 0.1}
    cfg["newcomers"] = {"enabled": True, "share": 0.25}
    items = [_card(n, 0.4) for n in range(20)] + [_card(100 + n, 0.05) for n in range(30)]
    today = date(2026, 12, 4)
    day, q, size = build.quality_day(list(items), cfg, {"model": StubModel(), "history": None}, 400, today)
    assert q == {"enabled": True, "bar": 0.15, "keep_rate": 0.25, "over_bar": 20, "just_out": 0, "thin_day": 0, "long_shots": 2, "held": 28}
    assert size == 22 and len(day) == 22                                        # nobody is a newcomer without a history: the day is the vetted cards
    shots = [i for i in day if i.long_shot]
    assert len(shots) == 2 and all(i.keep_p == 0.05 and "a long shot: shown to keep the ranking honest" in i.reasons for i in shots)
    again, _, _ = build.quality_day([_card(n, 0.4) for n in range(20)] + [_card(100 + n, 0.05) for n in range(30)], cfg, {"model": StubModel(), "history": None}, 400, today)
    assert {i.key for i in again if i.long_shot} == {i.key for i in shots}       # a rebuild of the day draws the same ones
    other, _, _ = build.quality_day([_card(n, 0.4) for n in range(20)] + [_card(100 + n, 0.05) for n in range(30)], cfg, {"model": StubModel(), "history": None}, 400, today + timedelta(days=1))
    assert {i.key for i in other if i.long_shot} != {i.key for i in shots}       # the next day draws others


def test_quality_day_tops_up_a_thin_day_and_does_nothing_without_a_model():
    from discovery import build

    cfg = _cfg()
    cfg["quality"] = {"floor": 0.6, "min_cards": 8, "long_shots": 0.0}
    items = [_card(n, 0.4) for n in range(5)] + [_card(100 + n, 0.14 - n * 0.01) for n in range(10)]
    day, q, size = build.quality_day(items, cfg, {"model": StubModel(), "history": None}, 400, date(2026, 12, 4))
    assert q["over_bar"] == 5 and q["thin_day"] == 3 and q["held"] == 7 and q["long_shots"] == 0 and size == 8
    back = [i for i in day if "under the usual bar: a thin day" in i.reasons]
    assert sorted(i.keep_p for i in back) == pytest.approx([0.12, 0.13, 0.14])                  # the best of what is under the bar
    same, q, size = build.quality_day(items, cfg, {"history": None}, 400)
    assert same is items and q == {"enabled": False} and size == 400
    cfg["quality"] = {"enabled": False}
    assert build.quality_day(items, cfg, {"model": StubModel()}, 400)[1] == {"enabled": False}


def test_the_public_card_carries_its_chance_and_health_names_a_refused_lastfm():
    from discovery import build

    it = _card(1, 0.4123)
    pub = build._public_item(it, None)
    assert pub["p"] == 0.412 and "long_shot" not in pub and "keep_p" not in pub
    it.long_shot = True
    assert build._public_item(it, None)["long_shot"] is True
    plain = Item(artist="A", title="B", sources=["deezer"])
    assert "p" not in build._public_item(plain, None)
    health = build._feed_health({"lastfm": {"ok": False, "calls": 5, "failed": 5, "error": "HTTP 403: Invalid API key", "since": "2026-12-02", "snapshot": "2026-11-28T03:00:00+00:00"}})
    row = health["last.fm (profile)"]
    assert row["ok"] is False and "2026-12-02" in row["error"] and "2026-11-28" in row["error"]
    assert "last.fm (profile)" not in build._feed_health({"lastfm": {"ok": True}}) and "last.fm (profile)" not in build._feed_health({})


# ---------- Last.fm refusing the key ----------

class Refused(Exception):
    def __init__(self, status=403, body=None):
        super().__init__(f"{status} for url: https://ws.audioscrobbler.com/2.0/?api_key=SECRET")
        self.response = type("R", (), {"status_code": status, "json": lambda self: body or {}})()


def test_lastfm_stops_asking_once_the_key_is_refused(caplog):
    from discovery.profile import LASTFM_TRIP, LastFm

    asked = []

    class Http:
        def get(self, url, **kw):
            asked.append(kw["params"]["method"])
            raise Refused(403, {"error": 10, "message": "Invalid API key - You must be granted a valid key by last.fm"})

    lf = LastFm(Http(), "SECRET")
    assert lf.enabled and lf.available and lf.status()["ok"]
    for _ in range(LASTFM_TRIP + 20):
        assert lf.call("artist.getsimilar", artist="Jungle") == {}
    assert len(asked) == LASTFM_TRIP and lf.down and not lf.available            # five refusals in a row, then not another request
    st = lf.status()
    assert st["ok"] is False and st["failed"] == LASTFM_TRIP and "403" in st["error"] and "error 10" in st["error"]
    assert "SECRET" not in caplog.text and "api_key" not in caplog.text           # the URL carries the key: it is never logged
    assert LastFm(Http(), None).call("x") == {} and LastFm(Http(), None).status()["error"] == "LASTFM_API_KEY is not set"


def test_a_passing_error_does_not_trip_the_breaker():
    from discovery.profile import LastFm

    answers = iter([Refused(403), Refused(403), {"ok": 1}, Refused(500), Refused(403), Refused(403), Refused(403), {"ok": 2}])

    class Http:
        def get(self, url, **kw):
            a = next(answers)
            if isinstance(a, Exception):
                raise a
            return a

    lf = LastFm(Http(), "k")
    got = [lf.call("m") for _ in range(8)]
    assert got[2] == {"ok": 1} and got[7] == {"ok": 2} and not lf.down            # a success in between starts the count again
    assert lf.failed == 6 and lf.calls == 8 and lf.status()["ok"] is True


def test_a_refused_profile_is_healed_from_the_last_good_one(sandbox):
    from discovery import profile as prof

    good = {
        "jungle": {"name": "Jungle", "affinity": 1.0, "kind": "direct", "mbid": "m-jungle", "via": ["lastfm:12month", "lastfm:history"]},
        "parcels": {"name": "Parcels", "affinity": 0.3, "kind": "similar", "mbid": "m-parcels", "via": ["Jungle"]},
        "tops": {"name": "TOPS", "affinity": 0.2, "kind": "genre", "mbid": None, "via": ["indie pop"]},
        "filed": {"name": "Filed", "affinity": 0.5, "kind": "saved", "mbid": None, "via": []},
    }
    prof.write_lastfm_snapshot(good, {"nu disco": 1.0, "indie pop": 0.8}, "2026-11-28T03:00:00+00:00")
    snap = prof.read_lastfm_snapshot()
    assert set(snap["artists"]) == {"jungle", "parcels", "tops"} and snap["built_at"].startswith("2026-11-28")   # the playlists are not Last.fm's to remember
    # what a build makes of the same station while Last.fm refuses: the charts, similar and genre artists are gone
    refused = {
        "jungle": {"name": "Jungle", "affinity": 0.6, "kind": "direct", "mbid": None, "via": ["lastfm:history"]},
        "brand new": {"name": "Brand New", "affinity": 0.4, "kind": "saved", "mbid": None, "via": []},
        "parcels": {"name": "Parcels", "affinity": 0.7, "kind": "saved", "mbid": None, "via": []},      # kept since: today's build knows them better
    }
    artists, tags = prof.heal_from_snapshot(refused, {"synthpop": 1.0}, snap, {"tag_penalties": {"Indie Pop": -0.5}})
    assert artists["jungle"] == {"name": "Jungle", "affinity": 1.0, "kind": "direct", "mbid": "m-jungle", "via": ["lastfm:12month", "lastfm:history"]}
    assert artists["parcels"]["kind"] == "saved" and artists["parcels"]["affinity"] == 0.7 and artists["parcels"]["mbid"] == "m-parcels"
    assert artists["tops"]["kind"] == "genre" and artists["brand new"]["kind"] == "saved"
    assert tags == {"nu disco": 1.0, "indie pop": -0.5}                          # the snapshot's table, today's penalties
    assert prof.heal_from_snapshot(refused, {"synthpop": 1.0}, {"artists": {"x": "broken"}}, {})[1] == {"synthpop": 1.0}


def test_build_profile_heals_when_refused_and_remembers_a_good_build(monkeypatch, sandbox):
    from discovery import profile as prof

    monkeypatch.setattr(prof, "youtube_playlist_seeds", lambda cfg: ({}, {}, [], {}))
    monkeypatch.setattr(prof, "listenbrainz_similar", lambda http, mbid, limit: [])
    monkeypatch.setattr(prof.ArtistIds, "mbid", lambda self, name, hint=None: None)
    cfg = _cfg()
    cfg["profile"]["seed_artists"] = []
    prof.write_lastfm_snapshot({"jungle": {"name": "Jungle", "affinity": 1.0, "kind": "direct", "mbid": "m-jungle", "via": ["lastfm:12month"]},
                                "parcels": {"name": "Parcels", "affinity": 0.3, "kind": "similar", "mbid": None, "via": ["Jungle"]}}, {"nu disco": 1.0}, "2026-11-28T03:00:00+00:00")
    monkeypatch.setenv("LASTFM_API_KEY", "k")
    util.write_json(sandbox / "data" / "catalog_history.json", {"v": 2, "rows": [["Jungle", "Busy Earnin'", 900, True]]})   # what the build still knows by itself

    class Down:
        def __init__(self, *a, **k): pass
        def save(self): pass
        def get(self, url, **kw):
            if "audioscrobbler" in url:
                raise Refused(403, {"error": 10, "message": "Invalid API key"})
            return {}
    p = prof.build_profile(cfg, Down())
    assert p["lastfm"]["ok"] is False and "403" in p["lastfm"]["error"] and p["lastfm"]["snapshot"].startswith("2026-11-28") and p["lastfm"]["since"] == p["built_at"][:10]
    assert p["artists"]["jungle"]["via"] == ["lastfm:12month", "lastfm:history"] and p["artists"]["jungle"]["mbid"] == "m-jungle" and p["artists"]["parcels"]["kind"] == "similar" and p["tags"]["nu disco"] == 1.0
    assert p["counts"]["direct"] == 1 and p["counts"]["similar"] == 1
    assert prof.read_lastfm_snapshot()["built_at"].startswith("2026-11-28")       # a refused build never replaces the snapshot
    # a second refused build keeps the day the trouble started
    util.write_json(prof.PROFILE_PATH, {**p, "lastfm": {**p["lastfm"], "since": "2026-12-02"}})
    assert prof.build_profile(cfg, Down())["lastfm"]["since"] == "2026-12-02"


def test_the_catalog_keeps_its_history_when_lastfm_gives_less(monkeypatch, sandbox):
    """A play history only grows: a refused or short fetch never replaces the snapshot."""
    from discovery import catalog

    class NoNet:
        def __init__(self, *a, **k): pass
        def save(self): pass
    monkeypatch.setattr(catalog, "Http", NoNet)
    monkeypatch.setattr(catalog, "HISTORY_PATH", sandbox / "data" / "catalog_history.json")
    from discovery import profile as prof
    util.write_json(prof.PROFILE_PATH, {"artists": {"act 1": {"name": "Act 1", "affinity": 1.0, "kind": "direct"}}, "tags": {}, "saved": {}})
    monkeypatch.setenv("LASTFM_API_KEY", "k")
    rows = [[f"Act {n}", f"Song {n}", 10, False] for n in range(40)]
    util.write_json(catalog.HISTORY_PATH, {"v": catalog.HISTORY_VERSION, "fetched_at": "2026-11-01T00:00:00+00:00", "rows": rows})
    seen = {}

    def stop_after_history(*a, **k):
        seen["rows"] = len(util.read_json(catalog.HISTORY_PATH, {}).get("rows") or [])
        raise KeyboardInterrupt
    monkeypatch.setattr(catalog, "Deadline", stop_after_history)
    for answer in ([], rows[:10]):
        monkeypatch.setattr(catalog, "gather", lambda cfg, lastfm, answer=answer: answer)
        with pytest.raises(KeyboardInterrupt):
            catalog.build_catalog(_cfg())
        assert seen["rows"] == 40
    monkeypatch.setattr(catalog, "gather", lambda cfg, lastfm: rows + [["New", "Song", 1, False]])
    with pytest.raises(KeyboardInterrupt):
        catalog.build_catalog(_cfg())
    assert seen["rows"] == 41


# ---------- the new-act pool ----------

def test_the_new_act_pool_outlives_a_refused_lastfm_and_the_cursor_waits(monkeypatch, sandbox):
    from discovery import profile as prof
    from discovery.sources import HEALTH, lastfm_similar

    util.write_json(sandbox / "data" / "catalog_history.json", {"v": 2, "rows": [["Cut Copy", "Lights & Music", 900, True], ["Jungle", "Busy Earnin'", 300, False], ["Roosevelt", "Lovers", 200, False]]})
    profile = {"artists": {"jungle": {"name": "Jungle", "affinity": 1.0, "kind": "direct"}}, "tags": {}, "saved": {}}
    state = {"down": False, "asked": []}

    class FakeLastFm:
        def __init__(self, http, key):
            self.failed = self.calls = 0
            self.down = False
            self.error = None
        enabled = True
        @property
        def available(self): return not self.down
        def status(self): return {"ok": not self.down, "calls": self.calls, "failed": self.failed, "error": self.error}
        def call(self, method, **p):
            if state["down"]:
                self.failed += 1
                self.down = True
                self.error = "HTTP 403: refused"
                return {}
            state["asked"].append(p["track"])
            return {"similartracks": {"track": [{"name": f"Like {p['track']}", "match": "0.8", "artist": {"name": "Newcomer"}},
                                                {"name": "Shared", "match": "0.5", "artist": {"name": "Another Newcomer"}}]}}
    monkeypatch.setattr(prof, "LastFm", FakeLastFm)
    monkeypatch.setenv("LASTFM_API_KEY", "k")
    cfg = _cfg()
    cfg["sources"]["lastfm_similar"]["seeds_per_run"] = 2

    class NoNet:
        deadline = None
    first = {i.title: i for i in lastfm_similar.fetch(cfg, profile, NoNet())}
    assert len(state["asked"]) == 2 and "Shared" in first and len(first) == 3
    cache = util.read_json(sandbox / "data" / "cache" / "lastfm_similar.json", {})
    assert cache["cursor"] == 2 and len(cache["pool"]) == 3
    assert len(cache["pool"]["another newcomer|shared"]["by"]) == 2 and first["Shared"].fit == pytest.approx(sum(cache["pool"]["another newcomer|shared"]["by"].values()), abs=0.01)
    # Last.fm refuses: the pool is still served, the seeds not asked are still next, and health says what happened
    state["down"] = True
    second = {i.title for i in lastfm_similar.fetch(cfg, profile, NoNet())}
    assert second == set(first)
    assert util.read_json(sandbox / "data" / "cache" / "lastfm_similar.json", {})["cursor"] == 2
    assert HEALTH["lastfm_similar"]["ok"] is False and "403" in HEALTH["lastfm_similar"]["error"] and HEALTH["lastfm_similar"]["kept"] == 3
    # back again: the third seed is asked, and what it names joins the pool; an act played since is no newcomer any more
    state["down"] = False
    util.write_json(sandbox / "data" / "catalog_history.json", {"v": 2, "rows": [["Cut Copy", "Lights & Music", 900, True], ["Jungle", "Busy Earnin'", 300, False], ["Roosevelt", "Lovers", 200, False], ["Another Newcomer", "Shared", 3, False]]})
    third = {i.title for i in lastfm_similar.fetch(cfg, profile, NoNet())}
    assert len(state["asked"]) == 4 and "Shared" not in third and len(third) >= 2
    # nothing a seed has named for `pool_days` stays
    old = (date.today() - timedelta(days=60)).isoformat()
    assert lastfm_similar.prune({"a|b": {"by": {"x": 1.0}, "last": old}, "c|d": {"by": {"x": 0.2}, "last": date.today().isoformat()}}, date.today(), 45, 10).keys() == {"c|d"}


# ---------- the spin log ----------

SOMA = """<songs><song><title>Lovers</title><artist>Roosevelt</artist><album>Young Romance</album><date>{at}</date></song>
<song><title>Unknown Song</title><artist>Nobody</artist><album></album><date>{at}</date></song></songs>"""
PROFILE = {"artists": {"jungle": {"name": "Jungle", "affinity": 1.0, "kind": "direct"}, "roosevelt": {"name": "Roosevelt", "affinity": 0.7, "kind": "direct"}},
           "tags": {}, "saved": {}}


def test_the_spin_log_remembers_every_hour_and_forgets_after_its_days():
    from discovery import spins

    now = 1_800_000_000.0
    log = {}
    assert spins.add(log, "radio:X", [{"artist": "Jungle", "title": "Fire", "at": now - 3600}, {"artist": "", "title": "x"}, {"artist": "Roosevelt", "title": "Lovers", "album": "YR"}], now) == 2
    assert spins.add(log, "radio:X", [{"artist": "JUNGLE", "title": "Fire", "at": now - 60}, {"artist": "Jungle", "title": "Fire", "at": now - 7200}], now) == 0
    assert log["radio:X"]["jungle|fire"][3] == int(now - 60)                    # aired again: the newest airtime stands
    assert log["radio:X"]["roosevelt|lovers"] == ["Roosevelt", "Lovers", "YR", int(now)]
    spins.add(log, "radio:Y", [{"artist": "Old", "title": "Song", "at": now - 3 * 86400}], now)
    spins.prune(log, 2, now)
    assert set(log) == {"radio:X"}                                              # a channel with nothing recent leaves the log


def test_the_radio_sources_read_the_log_beside_what_just_aired(sandbox):
    from discovery import spins
    from discovery.sources import HEALTH, difm, radio

    now = int(time.time())
    aired = now - now % 3600 - 3600   # DI.FM's ISO airtime: within the log's days whenever the test runs (a fixed date aged out of it)
    aired_iso = datetime.fromtimestamp(aired, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    cfg = _cfg()
    cfg["sources"]["radio"].update({"kexp": False, "somafm": ["poptron"]})
    cfg["sources"]["difm"]["channels"] = ["electropop", "nudisco"]
    calls = []

    class Http:
        def __init__(self, up=True):
            self.up = up

        def get(self, url, **kw):
            calls.append(url)
            if not self.up:
                raise RuntimeError("down")
            if url.endswith("/songs/poptron.xml"):
                return SOMA.format(at=now - 120)
            if url == difm.CHANNELS:
                return [{"id": 7, "key": "electropop"}, {"id": 8, "key": "nudisco"}]
            if url == difm.HISTORY.format(id=7):
                return [{"type": "track", "display_artist": "Jungle", "display_title": "Fire", "started": now - 300}, {"type": "ad", "track": "Advert"}]
            if url == difm.HISTORY.format(id=8):
                return [{"type": "track", "track": "Nobody - Nothing", "started": aired_iso}]
            raise AssertionError(url)

    # the hourly job: what the channels aired goes into the log, whoever played it
    heard = spins.collect(cfg, Http())
    assert heard == {"radio:SomaFM poptron": 2, "radio:DI.FM electropop": 1, "radio:DI.FM nudisco": 1}
    assert spins.collect(cfg, Http()) == {"radio:SomaFM poptron": 0, "radio:DI.FM electropop": 0, "radio:DI.FM nudisco": 0}   # the same hour again adds nothing
    stations = spins.read()
    assert stations["radio:SomaFM poptron"]["nobody|unknown song"][0] == "Nobody" and stations["radio:DI.FM nudisco"]["nobody|nothing"][3] == aired
    # an earlier hour the build never saw
    spins.add(stations, "radio:SomaFM poptron", [{"artist": "Jungle", "title": "Back On 74", "at": now - 9 * 3600}])
    spins.add(stations, "radio:DI.FM electropop", [{"artist": "Roosevelt", "title": "Lovers", "at": now - 30 * 3600}, {"artist": "Jungle", "title": "Too Old", "at": now - 5 * 86400}])
    util.write_json(spins.path(), {"v": spins.SPINS_VERSION, "stations": stations})

    out = radio.fetch(cfg, PROFILE, Http())
    assert [(i.artist, i.title) for i in out] == [("Roosevelt", "Lovers"), ("Jungle", "Back On 74")]       # just aired, then the logged hour; only your artists
    assert HEALTH["radio:SomaFM poptron"] == {"ok": True, "entries": 3, "kept": 2, "error": None}
    out = difm.fetch(cfg, PROFILE, Http())
    assert [(i.artist, i.title, i.release_date) for i in out] == [("Jungle", "Fire", datetime.fromtimestamp(now - 300, util.UTC).date()), ("Roosevelt", "Lovers", datetime.fromtimestamp(now - 30 * 3600, util.UTC).date())]
    assert HEALTH["radio:DI.FM electropop"]["entries"] == 2                                              # the play of five days ago is past `log_days`
    # a channel that is down right now still gives what the log heard; with no log either it is reported as down
    out = radio.fetch(cfg, PROFILE, Http(up=False))
    assert [(i.artist, i.title) for i in out] == [("Roosevelt", "Lovers"), ("Jungle", "Back On 74")] and HEALTH["radio:SomaFM poptron"]["ok"] is True
    spins.path().unlink()
    assert radio.fetch(cfg, PROFILE, Http(up=False)) == [] and HEALTH["radio:SomaFM poptron"]["ok"] is False
    # a failing collect never raises and leaves the log readable
    assert spins.collect(cfg, Http(up=False)) == {} and spins.read() == {}


def test_cli_knows_the_spins_command(monkeypatch):
    from discovery import cli, spins

    ran = []
    monkeypatch.setattr(spins, "collect", lambda cfg, http=None: ran.append(1) or {})
    assert cli.main(["spins"]) == 0 and ran == [1]
