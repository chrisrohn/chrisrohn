"""Offline tests for the ride-to-Garmin path's edges, the trainer / outside switch, and the plan reading what you've done."""
from __future__ import annotations

import base64
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # the repo root, so `import fitness` works from anywhere

from fitness import build, config, demo, garmin, plan, venue  # noqa: E402
from fitness import metrics as m  # noqa: E402
from fitness.activities import activity, merge  # noqa: E402
from fitness.store import Store  # noqa: E402

WINTER, SUMMER = date(2027, 1, 11), date(2027, 6, 14)


@pytest.fixture
def cfg():
    return config.load()


def _code(body) -> str:
    return venue.PREFIX + base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")


def _days(cfg, today, **kw):
    return plan.season(today, 40.0, 40.0, cfg, adapt=kw or None)["days"]


# ── the switch ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_venue_is_saved_cleaned_and_loaded(tmp_path):
    with Store(tmp_path / "v.db") as store:
        assert venue.load(store, WINTER) == {"mode": "auto", "since": None, "days": {}, "at": 0}
        venue.save(store, _code({"mode": "out", "since": "2027-01-11", "at": 1_800_000_000_000, "cal": "in", "x": "<b>",
                                 "days": {"2027-01-16": "in", "2027-01-17": "moon", "nope": "in", "2031-01-01": "in"}}), WINTER)
        assert venue.load(store, WINTER) == {"mode": "out", "since": "2027-01-11", "cal": "in", "at": 1_800_000_000_000, "days": {"2027-01-16": "in"}}
        for bad in ("venue:%%%", _code([1]), "venue:"):
            with pytest.raises(ValueError):
                venue.save(store, bad, WINTER)


def test_the_switch_moves_a_day_or_the_season_and_ends_with_it(cfg):
    assert plan.on_trainer(WINTER, cfg) and not plan.on_trainer(SUMMER, cfg)
    cfg["venue"] = {"mode": "out", "since": WINTER.isoformat(), "days": {"2027-01-16": "in"}}
    assert not plan.on_trainer(WINTER, cfg) and plan.on_trainer(date(2027, 1, 16), cfg)
    assert plan.on_trainer(date(2027, 12, 5), cfg)                      # next winter is by the calendar again
    cfg["venue"] = {"mode": "in", "since": "2026-11-20", "days": {}}
    assert plan.on_trainer(date(2026, 11, 25), cfg) and not plan.on_trainer(date(2027, 3, 2), cfg)


def test_every_switchable_day_carries_its_other_version(cfg):
    days = _days(cfg, WINTER)
    both = [d for d in days if d["other"]]
    assert both and all(d["other"]["indoor"] != d["indoor"] and d["other"]["title"] and d["other"]["steps"] for d in both if d["steps"])
    cfg["venue"] = {"mode": "out", "since": WINTER.isoformat(), "days": {}}
    out = _days(cfg, WINTER)
    assert not any(d["indoor"] for d in out if d["trainer_season"])
    assert all(d["other"]["indoor"] for d in out if d["other"])


# ── the ride's way to Garmin ──────────────────────────────────────────────────────────────────────────────────────
def test_garmin_upload_refusals_are_raised(cfg, monkeypatch):
    answer: dict = {"detailedImportResult": {"successes": [{"internalId": 1}], "failures": []}}

    class Client:
        def upload_activity(self, path):
            return answer
    monkeypatch.setattr(garmin, "_client", lambda cfg, **kw: Client())
    garmin.upload(cfg, "r.tcx")
    answer["detailedImportResult"] = {"successes": [], "failures": [{"messages": [{"code": 1, "content": "Bad file"}]}]}
    with pytest.raises(RuntimeError, match="Bad file"):
        garmin.upload(cfg, "r.tcx")


def test_two_recordings_of_one_ride_are_one_ride():
    def act(id_, source, start, mins):
        return activity(id=id_, source=source, kind="cycling", start=datetime.fromisoformat(start), duration_s=mins * 60, moving_s=mins * 60, distance_m=mins * 400)
    got = merge([act("ride:1", "ride", "2027-01-09T10:00", 90), act("garmin:9", "garmin", "2027-01-09T10:25", 60), act("garmin:10", "garmin", "2027-01-09T15:00", 40)])
    assert [a["id"] for a in sorted(got, key=lambda a: a["start"])] == ["garmin:9", "garmin:10"]   # the phone's copy ran longer, and it's still that ride


# ── the plan reads what you've done ───────────────────────────────────────────────────────────────────────────────
def test_a_light_fortnight_is_eased_back_in():
    today, start = date(2027, 1, 11), date(2026, 9, 1)
    load = {(start + timedelta(days=i)).isoformat(): 45.0 for i in range((today - start).days - 14)}
    state = {(start + timedelta(days=i)).isoformat(): {"ctl": 40.0, "atl": 40.0} for i in range((today - start).days + 1)}
    assert plan.light_weeks(load, state, today)
    full = {(start + timedelta(days=i)).isoformat(): 45.0 for i in range((today - start).days)}
    assert plan.light_weeks(full, state, today) is None


def test_the_long_ride_grows_a_little_a_week(cfg):
    today = date(2027, 3, 1)
    cfg["plan"]["today"] = today
    opt = {"long_ride_h": 2.0, "long_ride_full": 3.0}
    caps = [plan._long_cap(opt, today + timedelta(weeks=w), cfg) for w in range(20)]
    assert caps[0] == 2.0 and caps[-1] == 3.0 and all(b <= a * plan.LONG_GROWS + 1e-9 for a, b in zip(caps, caps[1:], strict=False))


def test_strength_starts_by_learning_the_lifts(cfg):
    fresh = json.dumps(_days(cfg, WINTER, strength_recent=0)[:14])
    used = json.dumps(_days(cfg, WINTER, strength_recent=12)[:14])
    assert fresh != used


def test_the_review_judges_everything_worst_first(tmp_path, cfg):
    with Store(tmp_path / "d.db") as store:
        demo.populate(store, WINTER, days=200)
        data = build.assemble(cfg, store.days(), store.activities(), WINTER, traces=store.prefixed("stream:"))
    r = data["review"]
    rank = [("fix", "watch", "good").index(x["state"]) for x in r["items"]]
    assert rank == sorted(rank) and r["good"] == rank.count(2) and r["of"] == len(rank) and r["headline"]
    assert data["venue"]["mode"] == "auto" and "error" not in data["venue"]


def test_no_watch_data_is_said_not_guessed():
    call = m.recommend(None, None, "2027-01-04")
    assert call["title"] == "No readiness today" and "Jan 4" in call["detail"]
