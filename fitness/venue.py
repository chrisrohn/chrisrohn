"""Trainer or outside: the app's switch for where a ride happens, synced so the plan is built around it.

The calendar's default ([indoor] in config.toml) is the trainer from December to February and outside the rest of the
year. The switch changes one day ("days": {"2027-01-09": "out"}) or the season ("mode": "in" / "out", or "auto" for the
calendar again; plan.venue_of says how long it holds). On the phone it works at once, because each planned ride carries
its other version (plan._other); the phone also sends it as a `service` run's code, "venue:" + base64url JSON, and the
next plan is built around it: load per hour, long-ride length, sessions, and commutes, which come back in winter when
you say you're riding outside. Kept in the store as kv "venue".
"""
from __future__ import annotations

import base64
import json
from datetime import date

PREFIX = "venue:"
KEEP_BACK, AHEAD = 7, 120      # days: choices older than a week are history, further out than four months is a typo


def _clean(body: dict, today: date) -> dict:
    at = body.get("at")                                         # when it was chosen (ms): the newest choice wins between devices
    out: dict = {"mode": "auto", "since": None, "days": {}, "at": int(at) if isinstance(at, int | float) and 0 < at < 1e14 else 0}
    if body.get("mode") in ("in", "out"):
        try:
            since = date.fromisoformat(str(body.get("since")))
        except ValueError:
            since = today
        out["mode"], out["since"] = body["mode"], min(since, today).isoformat()
        if body.get("cal") in ("in", "out"):                    # the season it was chosen in: the phone ends it with that season
            out["cal"] = body["cal"]
    for day, where in (body.get("days") if isinstance(body.get("days"), dict) else {}).items():
        try:
            d = date.fromisoformat(day)
        except (TypeError, ValueError):
            continue
        if where in ("in", "out") and -KEEP_BACK <= (d - today).days <= AHEAD:
            out["days"][day] = where
    return out


def save(store, code: str, today: date) -> str:
    raw = code.strip().removeprefix(PREFIX)
    try:
        body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError as e:                                     # bad base64, bad UTF-8 and bad JSON all are
        raise ValueError("that trainer / outside choice couldn't be read") from e
    if not isinstance(body, dict):
        raise ValueError("that trainer / outside choice couldn't be read")
    v = _clean(body, today)
    store.set("venue", json.dumps(v, separators=(",", ":")))
    return {"in": "on the trainer", "out": "outside", "auto": "by the calendar"}[v["mode"]] + (f", {len(v['days'])} day(s) of their own" if v["days"] else "")


def load(store, today: date) -> dict:
    return _clean(json.loads(store.get("venue") or "null") or {}, today)
