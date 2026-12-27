"""Turns the store into the site: one self-contained dist/index.html with the numbers inlined (no server, no CDN)."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import shutil
import statistics
import zlib
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from fitness import bike, feel, fuel, power, raceday, review, streams
from fitness import course as coursem
from fitness import metrics as m
from fitness import weather as wxm
from fitness import workouts as wo
from fitness.activities import merge
from fitness.config import DIST_DIR, SITE_DIR, nth_weekday, race_dates, workday
from fitness.plan import _replaced, adapt, fit, in_indoor, light_weeks, season

CHART_DAYS, SLEEP_DAYS, WEEKS = 180, 90, 16


def _iso(d: date) -> str:
    return d.isoformat()


def assemble(cfg: dict, days: dict[str, dict], raw_acts: list[dict], today: date, profile: dict | None = None,
             now: datetime | None = None, weather: dict | None = None, bike_state: dict | None = None,
             traces: dict[str, str] | None = None, felt: dict | None = None, race_weather: dict | None = None) -> dict:
    days = {k: v for k, v in days.items() if not v.get("empty") and k <= _iso(today)}
    acts = [a for a in merge(raw_acts) if a["start"][:10] <= _iso(today)]
    raced = race_rides(acts, cfg)
    th = m.thresholds(cfg, acts, days, today)
    if not cfg["athlete"]["lthr"] and traces:   # threshold HR learned from your hardest sustained efforts, not 89% of max
        learned = streams.lthr_from(acts, {k: json.loads(v) for k, v in traces.items()}, today, th["max_hr"])
        if learned:
            th = {**th, "lthr": learned["lthr"], "lthr_learned": learned}
    m.mark_commutes(acts, cfg)
    for a in acts:
        a["load"], a["load_src"] = m.session_load(a, th)
        a["end"] = (datetime.fromisoformat(a["start"]) + timedelta(seconds=a["duration_s"])).isoformat()

    first = min([date.fromisoformat(a["start"][:10]) for a in acts] + [date.fromisoformat(k) for k in days] + [today - timedelta(days=CHART_DAYS)])
    load = m.daily_load(acts, first, today)
    rows = m.pmc(load)
    by_day = {r["date"]: r for r in rows}
    need = cfg["athlete"]["sleep_need_hours"]

    sleep = {k: s for k, d in days.items() if (s := m.sleep_score(d.get("sleep"), need))}
    def score_all(custom: dict | None = None) -> dict[str, dict]:
        out = {}
        for k in sorted(days):
            prev = by_day.get(_iso(date.fromisoformat(k) - timedelta(days=1)))
            form = {"tsb": by_day[k]["tsb"], "acwr": prev["acwr"] if prev else None} if k in by_day else None
            if r := m.readiness(k, days, sleep.get(k), form, custom=custom):
                out[k] = r
        return out

    ready = score_all()
    personal = m.personal_weights(ready, acts)             # readiness weighted by what predicts your good days
    if personal:
        ready = score_all(personal["weights"])

    t, y = _iso(today), _iso(today - timedelta(days=1))
    commute = m.commute_profile(acts, cfg, today)
    # race length from your own editions, the easing back in after light weeks, and the threshold tests already ridden
    eased_in = light_weeks(load, by_day, today)
    cfg = {**cfg, "races": own_hours(cfg["races"], raced), "plan": {**cfg["plan"], "today": today, "ease_in": today if eased_in else None,
                                                                 "tests_done": _tests_done(acts)}}
    cfg = {**cfg, "commute": {**cfg["commute"], "profile": commute}}   # the planner prices commutes from your own history
    # the forecast (weather.py): the planner keeps commutes and long rides off wet days, and the calls get what to wear
    route = wxm.route(acts, cfg, today)
    wx = wxm.Wx(weather) if weather else None
    if wx:
        cfg = {**cfg, "forecast": _forecast(wx, route, cfg, today, commute)}
    habits = m.habits(acts, today)
    cfg, fit_notes = fit(cfg, habits)                                     # the plan fitted to how you actually ride
    state = by_day.get(y, {"ctl": 0, "atl": 0})
    # what this week has to absorb: sessions that didn't happen (plan.adapt), judged by the local time of this build
    now = now or datetime.now()
    hour = now.hour if now.date() == today else 6
    commute_days = {date.fromisoformat(a["start"][:10]) for a in acts if a.get("commute")}
    # this morning's readiness (and check-in) decides today's intensity before the plan is built, so the plan you get is
    # the one to follow: a hard day the body isn't ready for becomes easy, and its session moves to a free day this week
    pre = feel.ease(m.recommend(ready.get(t), None), feel.blended(ready.get(t), (felt or {}).get("checkins", {}).get(t)), None)
    adjust = adapt(today, hour, cfg, load, commute_days, by_day,
                   {"level": pre.get("level"), "score": (ready.get(t) or {}).get("score")} if ready.get(t) or pre.get("eased") else None)
    monday = _iso(today - timedelta(days=today.weekday()))
    lifted = sorted({a["start"][:10] for a in acts if a["group"] == "strength" and a["start"][:10] >= monday})
    adjust["strength_done"] = len(lifted)                                 # this week's strength quota counts what's logged
    since_lift = _iso(today - timedelta(days=56))
    adjust["strength_recent"] = len({a["start"][:10] for a in acts if a["group"] == "strength" and a["start"][:10] >= since_lift})
    plan = season(today, state["ctl"], state["atl"], cfg, done_today=load.get(t, 0), adapt=adjust)
    # every other distance option of every race, so the page can compare "100k or 50k?" side by side
    variants = {}
    if plan:
        for r in plan["races"]:
            for o in r["options"]:
                if o["key"] != r["option"]:
                    variants[f"{r['name']}|{o['key']}"] = season(today, state["ctl"], state["atl"], cfg, load.get(t, 0), {r["name"]: o["key"]}, adjust)
    if plan:
        plan["adjustments"] = adjust["notes"] + _rebooked(plan, adjust, today)
        if adjust.get("week_scale"):
            plan["adjustments"].append(f"You've ridden {adjust['week_done']} TSS since Monday, so the rest of this week is trimmed to about "
                                       f"{round(adjust['week_scale'] * 100)}% of plan: the week lands on its target instead of over it.")
        if eased_in and plan["days"][0]["phase"] in ("base", "build"):
            plan["adjustments"].append(f"The last two weeks came to {eased_in['ridden']} TSS against your usual {eased_in['usual']}, so the first week back is an easy one: "
                                       "tempo instead of intervals, no test, and the build picks up from there.")
        fit_notes += _outlook(plan, variants, habits)
    plan_today = plan["days"][0] if plan else None
    ready_today = ready.get(t)
    last_night = max((k for k, d in days.items() if (d.get("sleep") or {}).get("total")), default=None)
    rec = m.recommend(ready_today, plan_today, last_night)
    # room for an extra, optional commute: this week's ridden and still-booked commutes under commute.per_week's most
    sunday = _iso(today + timedelta(days=6 - today.weekday()))
    booked = adjust["commutes_done"] + sum(1 for d in (plan["days"] if plan else []) if d["date"] <= sunday and d.get("commute"))
    room = booked < cfg["commute"]["per_week"][1]
    commute_wx = _commute_wx(wx, route, today, commute) if wx and commute else None
    commute_today = None if today in adjust["no_commute"] else m.commute_call(ready_today, plan_today, today, cfg, commute, th, room, commute_wx)
    clock = now or datetime.now()
    rode_in = any(a.get("commute") and a.get("leg") == "in" and a["start"][:10] == t for a in acts)
    if commute_today and rode_in and clock.date() == today and plan_today and plan_today.get("commute"):
        commute_today = m.ride_home(commute_today, days.get(t, {}), plan_today, clock, route["depart"]["home"])   # the afternoon's second look
    if commute_today and plan_today and plan_today.get("commute"):   # on a commute day the commute call is the day's call
        if commute_today.get("weather") and commute_today["verdict"] == "skip":   # the weather's no, not the body's: train later
            rec = {"level": plan_today["level"], "title": "Drive today, train this evening",
                   "detail": f"{commute_today['detail']} {_replaced(plan_today)[:1].upper()}{_replaced(plan_today)[1:]}."}
        else:
            level = {"skip": "rest", "easy": "easy", "optional": "easy"}.get(commute_today["verdict"], plan_today["level"])
            rec = {"level": level, "title": commute_today["title"], "detail": commute_today["detail"]}
    felt = felt or {"checkins": {}, "rpe": {}}
    feel_now = feel.blended(ready_today, felt["checkins"].get(t))      # this morning's check-in, from the app
    rec = feel.ease(rec, feel_now, plan_today)
    today_wx = _today_wx(wx, plan_today, cfg, today, now or datetime.now(), commute_today) if wx else None
    if plan:
        for d in plan["days"][:16]:
            d["wx"] = wx.outlook(date.fromisoformat(d["date"])) if wx else None

    # sleep debt and regularity over the last week / fortnight
    recent_nights = [days[_iso(today - timedelta(days=i))].get("sleep") for i in range(14) if _iso(today - timedelta(days=i)) in days]
    recent_nights = [n for n in recent_nights if n and n.get("total")]
    debt = sum(need - n["total"] / 3600 for n in recent_nights[:7]) if recent_nights else None
    mids = [x for x in (m.midpoint_minutes(n) for n in recent_nights) if x is not None]
    regularity = statistics.pstdev(mids) if len(mids) >= 5 else None

    now_row = by_day.get(t, {})
    week_ago = by_day.get(_iso(today - timedelta(days=7)), {})
    form_now = {"ctl": now_row.get("ctl"), "atl": now_row.get("atl"), "tsb": now_row.get("tsb"), "acwr": by_day.get(y, {}).get("acwr"),
                "monotony": by_day.get(y, {}).get("monotony"), "ramp": round(now_row.get("ctl", 0) - week_ago.get("ctl", 0), 1) if week_ago else None}

    chart_from = _iso(today - timedelta(days=CHART_DAYS - 1))
    sleep_from = _iso(today - timedelta(days=SLEEP_DAYS - 1))

    markers = {}
    for key in m.MARKERS:
        series = []
        for d in m.daterange(today - timedelta(days=SLEEP_DAYS - 1), today):
            k = _iso(d)
            prior = [v for v in (m.markers_for(days[x]).get(key) for x in (_iso(d - timedelta(days=i)) for i in range(1, 61)) if x in days) if v is not None]
            base = m.baseline(prior, m.MARKERS[key][2])
            v = m.markers_for(days[k]).get(key) if k in days else None
            series.append({"date": k, "v": v, "mean": round(base[0], 2) if base else None, "sd": round(base[1], 2) if base else None})
        markers[key] = {"label": m.MARKERS[key][3], "unit": m.MARKERS[key][4], "better": "higher" if m.MARKERS[key][0] > 0 else "lower", "series": series}

    sleep_rows = []
    for d in m.daterange(today - timedelta(days=SLEEP_DAYS - 1), today):
        k = _iso(d)
        n = (days.get(k) or {}).get("sleep")
        s = sleep.get(k)
        sleep_rows.append({"date": k, "score": s["score"] if s else None, "label": s["label"] if s else None, "parts": s["parts"] if s else None,
                           "hours": s["hours"] if s else None, "garmin_score": n.get("garmin_score") if n else None,
                           **{st: round((n.get(st) or 0) / 3600, 2) if n else None for st in ("deep", "light", "rem", "awake")},
                           "start": n.get("start") if n else None, "end": n.get("end") if n else None})

    weeks = _weeks(acts, today)
    pairs = _pairs(days, acts, load, sleep, ready)

    editions = {}
    for race in cfg["races"]:
        rows_e = []
        for a in raced.get(race["name"], []):
            r = by_day.get(a["start"][:10], {})
            rows_e.append({"date": a["start"][:10], "name": a["name"], "moving_s": a["moving_s"], "elapsed_s": a.get("duration_s") or a["moving_s"],
                           "distance_m": a["distance_m"],
                           "elev_m": a["elev_m"], "avg_hr": a["avg_hr"], "np": a.get("np"), "ctl": r.get("ctl"), "tsb": r.get("tsb"),
                           "speed_kph": round(a["distance_m"] / a["moving_s"] * 3.6, 1) if a["moving_s"] else None})
        editions[race["name"]] = rows_e

    zones = [0.0] * 5
    for a in acts:
        if a.get("hr_zones") and a["start"][:10] >= _iso(today - timedelta(days=27)):
            zones = [z + (v or 0) for z, v in zip(zones, a["hr_zones"], strict=True)]

    trend = _weight_trend((profile or {}).get("weigh_ins") or [], today)
    weight = cfg["athlete"].get("weight_kg") or (trend or {}).get("kg") or (profile or {}).get("weight_kg")
    upkeep = bike.upkeep(acts, bike_state or {}, cfg, today, wx, weight, plan["races"] if plan else [])
    pwr = power.profile(acts, {k: json.loads(v) for k, v in (traces or {}).items()}, today, weight, th.get("ftp"))
    venue = {name: {k: wxm.Wx(raw) if raw else None for k, raw in pts.items()} for name, pts in (race_weather or {}).items()}
    races_soon = raceday.pages(plan, cfg, wx, th, weight, upkeep, today, editions=editions, venue=venue)

    ytd = [a for a in acts if a["start"][:4] == str(today.year) and a["group"] == "ride"]
    indoor = _indoor_season(acts, cfg, today)
    coverage = _coverage(days, today)
    coach = review.review(acts, {k: json.loads(v) for k, v in (traces or {}).items()}, days, load, by_day, th, plan, variants, habits, commute, cfg, today, editions)

    return {
        "generated": datetime.now().isoformat(timespec="minutes"), "today": t, "athlete": th, "need_hours": need, "units": cfg["athlete"]["units"],
        "now": {"readiness": ready_today, "recommendation": rec, "base_call": m.recommend(ready_today, None, last_night), "sleep": sleep.get(t), "form": form_now,
                "sleep_debt": round(debt, 1) if debt is not None else None, "regularity_min": round(regularity) if regularity is not None else None,
                "last_night": (days.get(t) or {}).get("sleep"), "last_night_date": last_night, "weather": today_wx,
                "bedtime": _bedtime(days, need, debt, plan, today, cfg, route), "personal": personal, "feel": feel_now},
        "pmc": [r for r in rows if r["date"] >= chart_from],
        "plan": plan,
        "review": coach,
        "venue": cfg.get("venue") or {"mode": "auto", "since": None, "days": {}, "at": 0},
        "variants": variants,
        "fit": {"habits": habits, "notes": fit_notes} if habits else None,
        "indoor": indoor,
        "sleep": sleep_rows,
        "markers": markers,
        "readiness": [{"date": k, "score": v["score"]} for k, v in sorted(ready.items()) if k >= sleep_from],
        "weeks": weeks,
        "zones": {"seconds": zones, "days": 28} if any(zones) else None,
        "insights": m.insights(pairs),
        "editions": editions,
        "recent": [{k: a.get(k) for k in ("id", "start", "name", "kind", "group", "offroad", "indoor", "commute", "leg", "moving_s", "distance_m", "elev_m", "avg_hr", "np", "load", "load_src")}
                   for a in reversed(acts[-25:])],
        "ytd": {"rides": len(ytd), "hours": round(sum(a["moving_s"] for a in ytd) / 3600, 1), "km": round(sum(a["distance_m"] for a in ytd) / 1000),
                "elev_m": round(sum(a["elev_m"] for a in ytd))},
        "coverage": coverage,
        "ride": _with_guide({**ride_config(cfg, th, plan, wx, now, rec), "brief": _brief(t, rec, ready_today, form_now, plan, commute, th),
                             "weight_kg": round(weight, 1) if weight else None, **_ride_power(pwr), "past": past_rides(acts, th, today)}, races_soon, editions, th, form_now),
        "commute": {**commute, "today": commute_today} if commute else None,
        "fuel": _fuel(cfg, plan, rec, commute_today, today, {**(profile or {}), **({"weight_kg": trend["kg"]} if trend else {})}, wx),
        "weight": trend,
        "bike": upkeep,
        "rides": _inside_rides(acts, traces, th, adjust, today),
        "recap": _recap(acts, by_day, adjust, plan, today),
        "strength": _strength_log(acts, plan, lifted, today),
        "power": pwr,
        "checkins": felt["checkins"], "rpe": {a["id"]: felt["rpe"][a["id"]] for a in acts[-60:] if a["id"] in felt["rpe"]},
        "race_day": races_soon,
        "counts": {"days": len(days), "activities": len(acts), "first": _iso(first)},
    }


def race_rides(acts: list[dict], cfg: dict) -> dict[str, list[dict]]:
    """Your past editions of each configured race, oldest first, each marked `race` (an hour raced teaches threshold
    heart rate, streams.lthr_from). One a year, the longest ride with the race's name in it within a week of its
    date: not the recon the weekend before, nor the spin to the start that shares the name."""
    out = {}
    for race in cfg["races"]:
        match = [w.lower() for w in race.get("match", [])]
        best: dict[str, dict] = {}
        for a in acts:
            day = date.fromisoformat(a["start"][:10])
            near = not race["every"] or abs((day - nth_weekday(race["every"], day.year)).days) <= 7
            if match and any(w in (a["name"] or "").lower() for w in match) and near and a["group"] == "ride" and not a.get("indoor"):
                y = a["start"][:4] if race["every"] else a["start"][:10]
                if y not in best or a["distance_m"] > best[y]["distance_m"]:
                    best[y] = a
        out[race["name"]] = [best[y] for y in sorted(best)]
        for a in out[race["name"]]:
            a["race"] = True
    return out


def own_hours(races: list[dict], raced: dict[str, list[dict]]) -> list[dict]:
    """Each distance option's expected hours from your own finishes: the median of the last three editions, scaled to the
    option's length (Riegel's exponent, 1.06, when the length differs a lot). The configured hours stand without one."""
    out = []
    for race in races:
        eds = [(a["distance_m"] / 1000, (a.get("duration_s") or a["moving_s"]) / 3600) for a in raced.get(race["name"], []) if a["distance_m"] and a["moving_s"]][-3:]
        opts = {}
        for k, o in race["options"].items():
            ratios = [(o["km"] / km, h) for km, h in eds if o["km"]]
            near = [h * r for r, h in ratios if 0.7 <= r <= 1.3]
            hours = near or [h * r ** 1.06 for r, h in ratios if 0.4 <= r <= 2.5]
            opts[k] = {**o, "hours": round(statistics.median(hours), 2), "hours_from": len(hours)} if hours else o
        out.append({**race, "options": opts})
    return out


def _tests_done(acts: list[dict]) -> list[str]:
    """The trainer season's threshold tests already ridden ("2026-open", "2026-late"; plan._session), found by name: Zwift's
    "Ramp Test" / "FTP Test", MyWoosh's, and ride mode's own "FTP ramp test" and "Threshold test"."""
    out = set()
    for a in acts:
        mm = int(a["start"][5:7])
        if a["group"] == "ride" and mm in (12, 1, 2) and re.search(r"\bramp\b|\b(ftp|threshold|20.?min)\W+(ramp )?test", a["name"] or "", re.I):
            out.add(f"{int(a['start'][:4]) - (mm < 7)}-{'late' if mm == 2 else 'open'}")
    return sorted(out)


def race_forecasts(store, cfg: dict, today: date, now: datetime, get=None) -> dict[str, dict]:
    """Each race's own forecast at its start (and finish) once it's within Open-Meteo's 16 days: race week's
    weather where you'll ride, not at home. Cached per point like the home forecast."""
    out = {}
    if not cfg.get("weather", {}).get("enabled", True):
        return out
    tz = cfg["athlete"]["timezone"]
    for r in cfg["races"]:
        _, nxt = race_dates(r, today)
        if not r.get("start_ll") or not 0 <= (nxt - today).days <= 15:
            continue
        pts = {}
        for k in ("start_ll", "finish_ll"):
            if r.get(k):
                kw = {"get": get} if get else {}
                pts[k[:-3]] = wxm.load(store, tuple(r[k]), tz, now, key_name=f"weather:{bike._race_key(r['name'])}:{k[:-3]}", **kw)
        out[r["name"]] = pts
    return out


def forecast_for(store, cfg: dict, today: date, now: datetime, get=None) -> dict | None:
    """The forecast for the store's rides (weather.py): where they start, fetched or from the 50-minute cache."""
    acts = merge(store.activities())
    m.mark_commutes(acts, cfg)
    where = wxm.route(acts, cfg, today)["where"]
    return wxm.load(store, where, cfg["athlete"]["timezone"], now, get) if get else wxm.load(store, where, cfg["athlete"]["timezone"], now)


def _weight_trend(weigh_ins: list, today: date) -> dict | None:
    """A smoothed weight from your weigh-ins (a 10-day exponential average, so one salty dinner doesn't move the fuel
    targets), the change over four weeks, and how recent it is. Nothing without a weigh-in in the last 30 days."""
    rows = [(date.fromisoformat(d), kg) for d, kg in weigh_ins if kg]
    if not rows or (today - rows[-1][0]).days > 30:
        return None
    ema, last = rows[0][1], rows[0][0]
    series = []
    for d, kg in rows:
        a = 1 - math.exp(-max(1, (d - last).days) / 10)
        ema, last = ema + a * (kg - ema), d
        series.append((d, ema))
    month = next((v for d, v in reversed(series) if (today - d).days >= 28), None)
    return {"kg": round(ema, 1), "last": rows[-1][0].isoformat(), "last_kg": rows[-1][1], "count": len(rows),
            "change_4w": round(ema - month, 1) if month is not None else None,
            "series": [[d.isoformat(), round(v, 2)] for d, v in series if (today - d).days <= 120]}


def _bedtime(days: dict, need_h: float, debt_h: float | None, plan: dict | None, today: date, cfg: dict, route: dict) -> dict | None:
    """Tonight's lights-out: your usual wake time on mornings like tomorrow (work day or not, from the last six weeks),
    minus your sleep need and 15 minutes to fall asleep, earlier when there's sleep debt or a hard day tomorrow."""
    tmr = today + timedelta(days=1)
    alike = workday(tmr, cfg)
    ends = []
    for i in range(42):
        d = today - timedelta(days=i)
        night = (days.get(_iso(d)) or {}).get("sleep") or {}
        if night.get("end") and workday(d, cfg) == alike:
            e = datetime.fromisoformat(night["end"])
            if 3 <= e.hour < 12:
                ends.append(e.hour * 60 + e.minute)
    if len(ends) < 5:
        return None
    wake = round(statistics.median(ends))
    tom = next((d for d in (plan or {}).get("days", []) if d["date"] == _iso(tmr)), None)
    reasons = []
    if tom and tom.get("commute"):                  # up in time for breakfast an hour before the ride in
        hh, mm = (int(x) for x in route["depart"]["in"].split(":"))
        if wake > hh * 60 + mm - 60:
            wake = hh * 60 + mm - 60
    extra = 0
    if debt_h is not None and debt_h > 3:
        extra += 30
        reasons.append(f"{debt_h:.1f} h of sleep debt this week")
    if tom and (tom["role"] in ("key", "long", "race") or tom.get("commute") == "workout"):
        extra += 15
        reasons.append(f"tomorrow's {tom['title'].lower()}")
    bed = (wake - round(need_h * 60) - 15 - extra) % 1440

    def clock(mins: int) -> str:
        h, mm = divmod(mins, 60)
        return f"{(h - 1) % 12 + 1}:{mm:02d} {'AM' if h < 12 else 'PM'}"
    return {"bed": clock(bed), "wake": clock(wake), "need": need_h, "reasons": reasons, "workday": alike,
            "ride_in": bool(tom and tom.get("commute"))}


def _recap(acts: list[dict], by_day: dict, adjust: dict, plan: dict | None, today: date) -> dict:
    """The week in two lines, for Sunday evening's notification: done against planned, fitness change, and next week."""
    monday = today - timedelta(days=today.weekday())
    rides = [a for a in acts if a.get("group") == "ride" and _iso(monday) <= a["start"][:10] <= _iso(today)]
    done_h = round(sum(a["moving_s"] for a in rides) / 3600, 1)
    planned_h = round(sum(p.get("minutes") or 0 for p in (adjust.get("planned") or {}).values()) / 60, 1)
    commutes = len({a["start"][:10] for a in rides if a.get("commute")})
    c0 = by_day.get(_iso(monday - timedelta(days=1)), {}).get("ctl")
    c1 = by_day.get(_iso(today), {}).get("ctl")
    fitness = f"Fitness {c0:.0f} → {c1:.0f}" if c0 is not None and c1 is not None else ""
    nxt = next((w for w in (plan or {}).get("weeks", []) if w["week"] == _iso(monday + timedelta(days=7))), None)
    ahead = ""
    if nxt:
        keys = ", ".join(dict.fromkeys(k for k in nxt["keys"] if not k.startswith("Race day"))) or "easy riding"
        ahead = f"Next week: {nxt['hours']} h, {keys}" + (f", {nxt['commutes']} commute{'s' if nxt['commutes'] != 1 else ''}" if nxt["commutes"] else "")
        ahead += f" ({nxt['phase']}{', an easy week' if nxt.get('recovery_week') else ''})."
    body = " · ".join(x for x in (f"{len(rides)} ride{'s' if len(rides) != 1 else ''}" + (f", {commutes} commute day{'s' if commutes != 1 else ''}" if commutes else ""),
                                   fitness) if x)
    return {"week": _iso(monday), "title": f"Your week: {done_h} h ridden" + (f" of {planned_h} planned" if planned_h else ""),
            "body": (body + ". " if body else "") + ahead}


def _strength_log(acts: list[dict], plan: dict | None, lifted: list[str], today: date) -> dict:
    """Strength this week (logged as a Garmin or Strava strength workout) against the plan's, and the last 8 weeks'."""
    sunday = _iso(today + timedelta(days=6 - today.weekday()))
    ahead = [d["date"] for d in (plan or {}).get("days", []) if d.get("strength") and d["date"] <= sunday and d["date"] not in lifted]
    since = _iso(today - timedelta(days=today.weekday() + 7 * 8))
    weeks = Counter(_iso(date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday()))
                    for d in {a["start"][:10] for a in acts if a["group"] == "strength" and since <= a["start"][:10] < _iso(today - timedelta(days=today.weekday()))})
    return {"done": lifted, "ahead": ahead, "per_week_8": round(sum(weeks.values()) / 8, 1)}


def _inside_rides(acts: list[dict], traces: dict[str, str] | None, th: dict, adjust: dict, today: date) -> dict | None:
    """From the rides' minute-by-minute traces (streams.py): aerobic decoupling on the long steady rides, and how
    this week's hard sessions measured up against the minutes at target they asked for."""
    if not traces:
        return None
    tr = {k: json.loads(v) for k, v in traces.items()}
    def usable(a: dict) -> dict | None:
        s = tr.get(a["id"])
        return s if s and not s.get("none") else None

    since = _iso(today - timedelta(days=120))
    long_rides = []
    for a in acts:
        steady = a.get("group") == "ride" and not a.get("commute") and a["start"][:10] >= since and a["moving_s"] >= 3600
        if steady and (s := usable(a)) and (d := streams.decoupling(s, bool(a.get("indoor")))):
            long_rides.append({"date": a["start"][:10], "name": a["name"], **d})
    long_rides = long_rides[-8:]
    lthr = th["lthr"]
    sessions = []
    for d, p in sorted((adjust.get("planned") or {}).items()):
        if d >= today:
            continue
        steps = [st for leg in p["legs"] for st in leg["steps"]] if p.get("legs") else (p.get("steps") or [])
        work = [st for st in steps if st["lo"] >= 88]
        traced = [s for a in acts if a["start"][:10] == _iso(d) and a.get("group") == "ride" and (s := usable(a))]
        if not work or not traced:
            continue
        expected = sum(st["min"] if st["min"] >= 4 else st["min"] / 2 for st in work)   # HR lags a short rep
        bpm = min(st["lo"] for st in work) * lthr / 100 - 2
        got = sum(streams.minutes_at(s, bpm) for s in traced)
        sessions.append({"date": _iso(d), "title": p["title"], "expected": round(expected), "actual": got,
                         "pct": min(100, round(got / expected * 100)) if expected else 100, "bpm": round(bpm)})
    hint = None
    if sum(1 for x in sessions if x["pct"] < 60) >= 2:
        hint = (f"Two of this week's hard sessions came in well under their heart-rate targets. If they felt as hard as they "
                f"should, your threshold heart rate ({lthr} bpm) is probably set too high: ride 30 minutes solo all-out, and put the "
                "average HR of the last 20 minutes in config.toml as lthr.")
    if not long_rides and not sessions:
        return None
    last = long_rides[-1] if long_rides else None
    return {"decoupling": long_rides, "latest": {**last, "verdict": streams.verdict(last["pct"])} if last else None,
            "sessions": sessions, "hint": hint, "traced": sum(1 for v in tr.values() if not v.get("none"))}


def _commute_wx(wx: wxm.Wx, route: dict, d: date, commute: dict) -> dict | None:
    """The forecast for each leg of a commute on day `d`, at your usual departure times and along the route."""
    legs, head = commute["legs"], route.get("bearing_in")
    out = {}
    for leg, heading in (("in", head), ("home", (head + 180) % 360 if head is not None else None)):
        hh, mm = (int(x) for x in route["depart"][leg].split(":"))
        out[leg] = wx.window(datetime.combine(d, datetime.min.time()).replace(hour=hh, minute=mm), legs[leg]["minutes"], heading)
    sun = wx.sun(d)
    out["sun"] = [x.strftime("%-I:%M") for x in sun] if sun else None
    return out if out["in"] or out["home"] else None


def _forecast(wx: wxm.Wx, route: dict, cfg: dict, today: date, commute: dict | None) -> dict[str, dict]:
    """For each of the next 16 days: is it a wet day for a long ride, and would a commute get rained on (or worse)?"""
    out = {}
    for i in range(16):
        d = today + timedelta(days=i)
        if d.isoformat() not in wx.days:
            break
        f = {"rain_day": wx.rain_day(d)}
        if commute and workday(d, cfg):
            legs = _commute_wx(wx, route, d, commute) or {}
            f["commute_wet"] = any(w and w["verdict"] in ("wet", "storm", "ice") for w in (legs.get("in"), legs.get("home")))
        out[d.isoformat()] = f
    return out


def _today_wx(wx: wxm.Wx, day: dict | None, cfg: dict, today: date, now: datetime, commute_today: dict | None) -> dict | None:
    """Today's weather for the Today card: on a commute day what the call already worked out; on an outdoor
    training day the best window to ride in, what to wear and whether you'll need lights."""
    units = cfg["athlete"]["units"]
    o = wx.outlook(today)
    if not o:
        return None
    out = {"outlook": o, "summary": f"{wxm.temp(o['lo'], units)} to {wxm.temp(o['hi'], units)}"
                                     + (f", {o['pop']}% chance of rain" if o["pop"] >= 30 else ", dry") + f", wind up to {wxm.speed(o['wind'], units)}"}
    if commute_today and commute_today.get("weather"):
        return {**out, "commute": commute_today["weather"]}
    if not day or day.get("indoor") or day.get("commute") or not day.get("minutes") or day["role"] in ("rest", "race", "strength"):
        return out
    evening = workday(today, cfg) and cfg["nutrition"].get("weekday_ride", "evening") == "evening"
    earliest = max(now if now.date() == today else datetime.min, datetime.combine(today, datetime.min.time()).replace(hour=17 if evening else 8))
    w = wxm.best_window(wx, today, day["minutes"], earliest)
    if not w:
        return out
    start = datetime.fromisoformat(w["start"])
    out["ride"] = {"when": f"{start.strftime('%-I:%M %p')}–{(start + timedelta(minutes=w['minutes'])).strftime('%-I:%M %p')}",
                   "line": wxm.describe(w, units), "kit": wxm.kit(w["feels"], w["verdict"] in ("wet", "showers")), "verdict": w["verdict"],
                   "lights": "Lights front and rear: part of it is in the dark." if w["dark"] else None}
    if w["verdict"] in ("wet", "storm", "ice"):
        out["ride"]["advice"] = "No dry window today: take the Plan B indoors." if day.get("alt") else "No dry window today: ride indoors."
    return out


def _outlook(plan: dict, variants: dict, habits: dict | None) -> list[str]:
    """An honest line when what you realistically ride doesn't reach a race's fitness target, and which option does."""
    if not habits:
        return []
    out = []
    for r in plan["races"]:
        if r["race_ctl"] >= r["target_ctl"] - 4:
            continue
        peak = f"peak week about {r['peak_week_h']:g} h" if r.get("peak_week_h") else f"about {habits['hours']['p75'] * 1.15:.1f} h a week"
        line = (f"Building safely from where you are ({peak}), {r['name']} race-morning "
                f"fitness lands near {r['race_ctl']:.0f} against the {r['label']}'s {r['target_ctl']:.0f}.")
        for o in r["options"]:
            v = variants.get(f"{r['name']}|{o['key']}")
            alt = next((x for x in (v or {}).get("races", []) if x["name"] == r["name"]), None)
            if alt and alt["race_ctl"] >= alt["target_ctl"] - 2:
                line += f" The {alt['label']} fits that ({alt['race_ctl']:.0f} of {alt['target_ctl']:.0f})."
                break
        else:
            line += " An extra hour a week, or a longer weekend ride, closes most of that gap."
        out.append(line)
    return out


def _rebooked(plan: dict, adjust: dict, today: date) -> list[str]:
    """Commutes the rebuilt week booked that Monday's plan didn't have: where a missed one went."""
    if not any("commute didn't happen" in n or "no commute today" in n for n in adjust["notes"]):
        return []
    sunday = today + timedelta(days=6 - today.weekday())
    new = [date.fromisoformat(d["date"]) for d in plan["days"] if d.get("commute") and today <= date.fromisoformat(d["date"]) <= sunday]
    added = [d for d in new if d not in adjust.get("base_commutes", set())]
    if added:
        days = " and ".join(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][d.weekday()] for d in added)
        return [f"To keep the week's riding, {days} {'is' if len(added) == 1 else 'are'} now a commute day."]
    return []


def _fuel(cfg: dict, plan: dict | None, rec: dict, commute_today: dict | None, today: date, profile: dict | None,
          wx: wxm.Wx | None = None) -> dict | None:
    """Today's and tomorrow's meals (fitness/fuel.py), with today as readiness and the commute call left it."""
    if not plan:
        return None
    days = [dict(d) for d in plan["days"]]
    for d in days[:3]:          # the bottles follow the forecast: the day's high when it's hot, else the middle of the day
        o = wx.outlook(date.fromisoformat(d["date"])) if wx else None
        if o:
            d["ride_temp"] = o["hi"] if o["hi"] >= 24 else (o["hi"] + o["lo"]) / 2
    if days and days[0]["date"] == _iso(today):
        d0 = days[0]
        if commute_today and d0.get("commute") and commute_today["verdict"] == "skip" and commute_today.get("weather"):
            d0.update(commute=None)              # driving for the weather: the session moves to the evening, the eating stays
        elif commute_today and d0.get("commute") and commute_today["verdict"] == "skip":
            d0.update(commute=None, role="rest", minutes=0, load=0)
        elif commute_today and d0.get("commute") and commute_today["verdict"] in ("easy", "optional"):
            d0.update(commute="easy", commute_workout=None)
        order = ["rest", "easy", "moderate", "hard"]
        if rec.get("level") in order and d0.get("level") in order and order.index(rec["level"]) < order.index(d0["level"]):
            d0["level"] = rec["level"]          # readiness eased the day: so does the eating
            if rec["level"] == "rest":
                d0.update(role="rest", minutes=0, load=0)
    weight = cfg["athlete"].get("weight_kg") or (profile or {}).get("weight_kg")
    return fuel.plan(days, today, cfg, weight, profile)


def _weeks(acts: list[dict], today: date) -> list[dict]:
    monday = today - timedelta(days=today.weekday())
    starts = [monday - timedelta(weeks=i) for i in range(WEEKS - 1, -1, -1)]
    out = {_iso(s): {"week": _iso(s), "ride": 0.0, "commute": 0.0, "indoor": 0.0, "other": 0.0, "km": 0.0, "elev_m": 0.0, "load": 0.0} for s in starts}
    for a in acts:
        d = date.fromisoformat(a["start"][:10])
        k = _iso(d - timedelta(days=d.weekday()))
        if k not in out:
            continue
        w = out[k]
        bucket = ("indoor" if a.get("indoor") else "commute" if a.get("commute") else "ride") if a["group"] == "ride" else "other"
        w[bucket] += a["moving_s"] / 3600
        w["km"] += a["distance_m"] / 1000
        w["elev_m"] += a["elev_m"]
        w["load"] += a["load"]
    return [{k: round(v, 2) if isinstance(v, float) else v for k, v in w.items()} for w in out.values()]


def _indoor_season(acts: list[dict], cfg: dict, today: date) -> dict | None:
    """The trainer season under way, or the last one: rides, hours, load and power, and how the FTP moved."""
    if not cfg["indoor"].get("start"):
        return None
    d = today
    while not in_indoor(d, cfg) and (today - d).days < 370:
        d -= timedelta(days=1)
    if not in_indoor(d, cfg):
        return None
    start = d
    while in_indoor(start - timedelta(days=1), cfg):
        start -= timedelta(days=1)
    end = d
    while in_indoor(end + timedelta(days=1), cfg):
        end += timedelta(days=1)
    rides = [a for a in acts if a["group"] == "ride" and a.get("indoor") and _iso(start) <= a["start"][:10] <= _iso(end)]
    outdoor = [a for a in acts if a["group"] == "ride" and not a.get("indoor") and _iso(start) <= a["start"][:10] <= _iso(end)]
    nps = [a["np"] for a in rides if a.get("np")]
    return {"start": _iso(start), "end": _iso(end), "current": in_indoor(today, cfg), "rides": len(rides), "outdoor_rides": len(outdoor),
            "hours": round(sum(a["moving_s"] for a in rides) / 3600, 1), "load": round(sum(a["load"] for a in rides)),
            "avg_np": round(sum(nps) / len(nps)) if nps else None, "with_power": len(nps),
            "ftp_start": m.estimate_ftp([a for a in rides if a["start"][:10] < _iso(start + timedelta(days=30))], start + timedelta(days=30), 30) or None,
            "ftp_end": m.estimate_ftp(rides, min(end, today), 30) or None}


def _pairs(days, acts, load, sleep, ready) -> dict[str, list[tuple[float, float]]]:
    late = defaultdict(bool)
    trained = set()
    for a in acts:
        k = a["start"][:10]
        trained.add(k)
        late[k] |= a["end"][11:13] >= "19"
    pairs: dict[str, list] = defaultdict(list)
    for k in sorted(days):
        nxt = _iso(date.fromisoformat(k) + timedelta(days=1))
        s_next = sleep.get(nxt)
        if s_next:
            pairs["load→sleep"].append((load.get(k, 0), s_next["score"]))
            if k in trained:
                pairs["late→sleep"].append((1 if late[k] else 0, s_next["score"]))
            if days[k].get("steps"):
                pairs["steps→sleep"].append((days[k]["steps"], s_next["score"]))
            if days[k].get("stress") is not None:
                pairs["stress→sleep"].append((days[k]["stress"], s_next["score"]))
        if nxt in ready:
            pairs["load→ready"].append((load.get(k, 0), ready[nxt]["score"]))
        n = days[k].get("sleep")
        if n and k in sleep and n.get("start"):
            start = datetime.fromisoformat(n["start"])
            pairs["bedtime→sleep"].append(((start.hour * 60 + start.minute - 720) % 1440, sleep[k]["score"]))
    return pairs


def _coverage(days: dict[str, dict], today: date) -> list[dict]:
    """What the watch actually delivered over the last 30 days: answers "is it the hardware or a paywall?"."""
    window = [days[k] for k in (_iso(today - timedelta(days=i)) for i in range(30)) if k in days]
    nights = [d.get("sleep") or {} for d in window]
    total = max(1, len(window))
    checks = [
        ("Sleep duration", sum(1 for n in nights if n.get("total")), "Yes", "Recorded by the Venu Sq"),
        ("Deep / light sleep", sum(1 for n in nights if n.get("deep")), "Yes", "Stage estimates from HR + motion"),
        ("REM sleep", sum(1 for n in nights if n.get("rem")), "Yes", "Stage estimates from HR + motion"),
        ("Overnight stress", sum(1 for n in nights if n.get("avg_stress") is not None), "Yes", "HRV-derived; the site's HRV stand-in"),
        ("Sleeping respiration", sum(1 for n in nights if n.get("resp")), "Yes", "From the optical HR signal"),
        ("Overnight Pulse Ox", sum(1 for n in nights if n.get("spo2")), "Optional", "Turn on Pulse Ox → During Sleep (costs battery)"),
        ("Resting HR", sum(1 for d in window if d.get("rhr")), "Yes", ""),
        ("Body Battery", sum(1 for d in window if d.get("bb_high") is not None), "Yes", ""),
        ("Overnight HRV (ms)", sum(1 for n in nights if n.get("hrv")), "No", "Needs Elevate v4+ HRV Status hardware (Venu 2 and later)"),
        ("Garmin Sleep Score", sum(1 for n in nights if n.get("garmin_score")), "No", "Firmware-gated; this site scores sleep itself"),
    ]
    return [{"field": f, "days": n, "of": total, "device": dev, "note": note} for f, n, dev, note in checks]


def past_rides(acts: list[dict], th: dict, today: date, limit: int = 40) -> list[list]:
    """The rides the route planner learns your speed from (site/route-core.js rider): the last year's outdoor road and gravel
    rides, newest first, as [km, meters climbed, moving minutes, average HR as a share of threshold HR (0 if none), dirt 0/1].
    Mountain biking is left out: singletrack says nothing about a road's speed. No dates, no places."""
    out = []
    for a in reversed(acts):
        if len(out) >= limit or a["start"][:10] < _iso(today - timedelta(days=365)):
            break
        kind = str(a.get("kind") or "").lower()
        if a["group"] != "ride" or a.get("indoor") or "mountain" in kind or "e-bike" in kind or "ebike" in kind:
            continue
        if (a.get("distance_m") or 0) < 8000 or (a.get("moving_s") or 0) < 1200:
            continue
        out.append([round(a["distance_m"] / 1000, 1), round(a.get("elev_m") or 0), round(a["moving_s"] / 60),
                    round(a["avg_hr"] / th["lthr"], 2) if a.get("avg_hr") and th.get("lthr") else 0, int("gravel" in kind)])
    return out


def ride_config(cfg: dict, th: dict, plan: dict | None, wx: wxm.Wx | None = None, now: datetime | None = None, rec: dict | None = None) -> dict:
    """What ride mode needs, and nothing else: HR anchors, the next week of sessions with their steps, and the next
    day and a half of hourly weather (ride mode's fallback when it can't fetch the conditions where you are).
    Today's session is the one the day's call allows (`rec`): ride mode never asks for more than the morning does."""
    days = []
    for d in (plan or {}).get("days", []):
        if d.get("legs"):
            days += [{"date": d["date"], "title": leg["title"], "session": d["session"], "minutes": leg["minutes"], "load": round(d["load"] / 2),
                      "indoor": False, "steps": leg["steps"], "leg": leg["leg"], "check": True} for leg in d["legs"]]
        elif d.get("steps") is not None and d.get("role") == "race":
            days += [{"date": d["date"], "title": "Race warm-up", "session": "Before the gun", "minutes": 20, "load": 15, "indoor": False,
                      "steps": [wo.step("Easy spin", 12, "z2", "Loosen up, nothing more"), wo.step("Race effort", 0.5, "race", "Start-line speed"),
                                wo.step("Easy", 1.5, "z1"), wo.step("Race effort", 0.5, "race", "Start-line speed"), wo.step("Easy, then to the corral", 5.5, "z1", "A gel 10 minutes before the gun")]},
                     {k: d[k] for k in ("date", "title", "session", "minutes", "load", "indoor")} | {"steps": [], "race": True}]
        elif d.get("steps") is not None:
            days.append({k: d[k] for k in ("date", "title", "session", "minutes", "load", "indoor", "steps", "trainer_season")}
                        | ({"other": {k: d["other"][k] for k in ("title", "session", "minutes", "indoor", "steps")}} if d.get("other") else {}))
    if plan and rec:
        days = _eased(days, rec, plan["days"][0] if plan["days"] else None)
    prof = cfg["commute"].get("profile")
    models = {leg: {"model": v["model"], "speed": v["speed"], "hr": v["hr"]} for leg, v in prof["legs"].items()} if prof else None
    nxt = (plan or {}).get("races", [{}])[0] if plan else {}
    race = {"name": nxt.get("name"), "date": nxt.get("date")} if nxt else None
    conf = next((r for r in cfg["races"] if r["name"] == nxt.get("name")), None) if nxt else None
    if race and conf and nxt.get("days_out", raceday.WINDOW_DAYS + 1) <= raceday.WINDOW_DAYS and (crs := raceday.edition_course(conf, nxt["date"])):
        race["course"] = coursem.share(crs, nxt["name"], int(nxt["date"][:4]))   # ride mode keeps it as a route, ready for race day
    return {"lthr": th["lthr"], "max_hr": th["max_hr"], "rest_hr": round(th["rest_hr"]), "sex": th["sex"], "ftp": round(th["ftp"]) if th.get("ftp") else 0, "days": days,
            "race": race,
            "wheel_m": cfg["ride"]["wheel_m"], "fuel_every_min": cfg["ride"]["fuel_every_min"], "units": cfg["athlete"]["units"], "commute": models,
            "drink": {k: v for k, v in {**fuel.RIDE_FUEL, **cfg.get("nutrition", {}).get("ride_fuel", {})}.items() if k in ("name", "carbs")},
            "wx": _ride_wx(wx, now or datetime.now()) if wx else None}


def race_guide(page: dict, eds: list[dict] | None, th: dict, form: dict | None = None) -> dict:
    """Ride mode's guide through the race, from the race-day page and your past editions: the personal record at this
    year's course length (an edition of a different length counts at its own pace, as racewx.expected scales it), the
    heart rate it was ridden at (what ride mode calibrates each section's target to), a target just under it, the
    settle band and the ceiling to stay under until the finale, the start, and the fueling."""
    km = (page.get("course") or {}).get("km") or 0
    best = None
    for e in eds or []:
        secs = e.get("elapsed_s") or e.get("moving_s")
        if not secs:
            continue
        ratio = km * 1000 / e["distance_m"] if km and e.get("distance_m") else 1.0
        if not 0.7 <= ratio <= 1.3:
            continue   # a ride to the start, or a broken recording
        scaled = abs(ratio - 1) > 0.03
        t = secs * ratio if scaled else secs
        if best is None or t < best["secs"]:
            best = {"date": e["date"], "secs": round(t), "raw_secs": round(secs), "scaled": scaled, "avg_hr": round(e["avg_hr"]) if e.get("avg_hr") else None,
                    "ctl": round(e["ctl"], 1) if e.get("ctl") is not None else None}
    lthr = th.get("lthr") or 160
    expected = round(page["expected"]["minutes"] * 60)
    # a record by a margin you can feel (1%, half a minute at least), never a target slower than the time you expect today
    target = min(best["secs"] - max(30, round(best["secs"] * 0.01)), max(expected, best["secs"] - round(best["secs"] * 0.03))) if best else expected
    gun = datetime.strptime(page["start"], "%I:%M %p")
    return {"gun": f"{page['date']}T{gun:%H:%M}", "wave": page.get("wave") or 0, "kind": page.get("kind"),
            "pr": best, "target_s": int(target), "expected_s": expected,
            "settle": [round(lthr * 0.92), round(lthr * 0.97)], "ceiling": round(lthr),
            "start_min": 6 if page.get("kind") == "mtb" else 0,
            "fuel": {"rate": page["fuel"]["rate"], "sips": page["fuel"]["sips"], "top_up": page["fuel"]["top_up"]},
            "ctl": round(form["ctl"], 1) if form and form.get("ctl") is not None else None,
            "tsb": round(form["tsb"]) if form and form.get("tsb") is not None else None}


def _with_guide(ride: dict, races_soon: list[dict], editions: dict, th: dict, form: dict | None) -> dict:
    """The next race's guide on ride mode's race (and its session that day steps aside for it: see ride_config)."""
    race = ride.get("race")
    page = next((p for p in races_soon if race and p["name"] == race.get("name")), None)
    if page and page["days_out"] <= raceday.WINDOW_DAYS:
        ride["race"] = {**race, "guide": race_guide(page, editions.get(page["name"]), th, form)}
    return ride


def _ride_power(pwr: dict | None) -> dict:
    """What ride mode's stamina needs from the power curve: critical power and W′ (the reserve above it), and eFTP
    for pacing when no FTP is set."""
    cp = (pwr or {}).get("cp") or {}
    return {"cp": cp.get("cp"), "w_prime_kj": cp.get("w_prime_kj"), "eftp": (pwr or {}).get("eftp")}


def _brief(today: str, rec: dict, ready: dict | None, form: dict, plan: dict | None = None, commute: dict | None = None, th: dict | None = None) -> dict:
    """Why today's ride is today's ride, for ride mode's start screen and its after-the-ride note: the call, readiness
    and what moved it, fitness and form, the next event's fitness target, the commute's efficiency trend, and where the
    heart-rate zones came from."""
    reasons = [r["text"] for r in (ready or {}).get("reasons", []) if r.get("tone") == "bad"] or [r["text"] for r in (ready or {}).get("reasons", [])]
    race = (plan or {}).get("races", [None])[0] if plan else None
    learned = (th or {}).get("lthr_learned")
    return {"date": today, "title": rec.get("title"), "level": rec.get("level"), "score": (ready or {}).get("score"),
            "why": [x.split(" — ")[0] if len(x) > 70 else x for x in reasons[:3]], "tsb": round(form["tsb"]) if form.get("tsb") is not None else None,
            "ctl": round(form["ctl"], 1) if form.get("ctl") is not None else None, "atl": round(form["atl"], 1) if form.get("atl") is not None else None,
            "target": {"ctl": race["target_ctl"], "race_ctl": race.get("race_ctl"), "days": race.get("days_out")} if race and race.get("target_ctl") else None,
            "ef_trend": (commute or {}).get("ef_trend_pct"),
            "zones": f"LTHR {learned['lthr']} learned from {learned['from']} ({learned['date']}, your best {learned['by']})" if learned else None}


EASED = ["rest", "easy", "moderate", "hard"]


def _eased(days: list[dict], rec: dict, plan_today: dict | None) -> list[dict]:
    """Today's ride-mode sessions held to the day's call when it's easier than the plan (readiness, the check-in, the
    commute call): intervals out, steady Z2 (or a recovery spin) in, with the reason ride mode shows and says at Start."""
    if not plan_today or rec.get("level") not in EASED or plan_today.get("level") not in EASED \
            or EASED.index(rec["level"]) >= EASED.index(plan_today["level"]):
        return days
    why = rec.get("title") or "Today's call says ease off"
    out = []
    for d in days:
        if d["date"] != plan_today["date"] or d.get("race") or d["title"] == "Race warm-up":   # race day is race day
            out.append(d)
            continue
        mins = round(d.get("minutes") or 60)
        if d.get("leg"):          # a commute leg: the same ride, steady the whole way
            zone = "z1" if rec["level"] == "rest" else "z2"
            steps = [wo.step("Steady, easy" if zone == "z2" else "Truly easy", mins, zone, "No intervals today")]
            out.append({**d, "title": f"{d['title']} (easy)", "steps": steps, "load": round(mins * (25 if zone == "z1" else 45) / 60), "check": d.get("check"), "eased": why})
        elif rec["level"] == "rest":
            m_ = min(30, mins)
            out.append({**d, "other": None, "title": "Recovery spin (optional)", "minutes": m_, "load": round(m_ * 25 / 60), "eased": why,
                        "steps": [wo.step("Recovery spin", m_, "z1", "Legs turning, nothing more — or take the day off")]})
        else:
            m_ = max(45, min(75, mins))
            out.append({**d, "other": None, "title": "Endurance (eased)", "minutes": m_, "load": round(m_ * 45 / 60), "eased": why,
                        "steps": wo.wu(10) + [wo.step("Endurance", m_ - 15, "z2", "Steady, conversational")] + wo.cd(5)})
    return out


def _ride_wx(wx: wxm.Wx, now: datetime) -> list[list]:
    """[hour, temp °C, feels °C, wind km/h, from °, gusts km/h, rain %] for the next 36 hours."""
    start = now.replace(minute=0, second=0, microsecond=0)
    out = []
    for i in range(36):
        key = (start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00")
        r = wx.hours.get(key)
        if r and r["temperature_2m"] is not None:
            out.append([key, round(r["temperature_2m"], 1), round(r["apparent_temperature"] if r["apparent_temperature"] is not None else r["temperature_2m"], 1),
                        round(r["wind_speed_10m"] or 0), round(r["wind_direction_10m"] or 0), round(r["wind_gusts_10m"] or 0), r["precipitation_probability"] or 0])
    return out


def _pack(obj: dict) -> str:
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = packer.compress(json.dumps(obj, separators=(",", ":")).encode()) + packer.flush()
    return base64.urlsafe_b64encode(packed).decode().rstrip("=")


def app_url(cfg: dict) -> str:
    """Where the installable app is hosted ([app] url), or "" for local-only use."""
    url = cfg.get("app", {}).get("url") or ""
    return url if not url or url.endswith("/") else url + "/"


def ride_link(cfg: dict, ride: dict, local: str) -> str:
    """The ride page with the config deflated into the #fragment (never sent to a server; short enough for a QR code):
    the hosted page, or the local copy when no hosted page is configured. Either way the page itself holds no data."""
    base = app_url(cfg) or local
    ride = {k: v for k, v in ride.items() if k != "past"}   # the planner's ride history too
    if (ride.get("race") or {}).get("course"):   # the race's course comes with the dashboard's data, not in a QR code
        ride = {**ride, "race": {k: v for k, v in ride["race"].items() if k != "course"}}
    return f"{base}{'ride.html' if base.endswith('/') else ''}#z={_pack(ride)}"


def phone_link(cfg: dict, data: dict) -> str | None:
    """The whole dashboard for the installed app on the phone, deflated into the #fragment (about 40 KB: a link to send
    yourself, not a QR code). The app keeps it in the phone's own storage."""
    base = app_url(cfg)
    return f"{base}#d={_pack(phone_data(data))}" if base else None


def phone_data(data: dict) -> dict:
    return {k: v for k, v in data.items() if k not in ("ride_qr", "phone_href", "ride_href")}


def ride_qr(link: str) -> str | None:
    """The QR code of the ride link, for the phone's camera, as an SVG data URI for an <img> (needs the optional segno
    package). A URI, not inline SVG markup: the page then takes no markup from its data at all (site/shell.js readData)."""
    if not link.startswith("https://"):
        return None
    try:
        import segno
    except ImportError:
        return None
    return segno.make(link, error="l", micro=False).svg_data_uri(scale=1, border=4, dark="#0b0b0b", light="#ffffff", omitsize=True)   # viewBox only: CSS sizes it


def csp(html: str) -> str:
    """Fill the page's Content-Security-Policy (site/csp.txt): only its own inline scripts (by hash) and its own files run, and
    it talks only to GitHub's API (the sync's private repository), Open-Meteo, OpenFreeMap's map tiles and the BRouter router."""
    hashes = [f"'sha256-{base64.b64encode(hashlib.sha256(m.group(1).encode()).digest()).decode()}'"
              for m in re.finditer(r"<script(?![^>]*application/json)[^>]*>(.*?)</script>", html, re.S)]
    policy = (SITE_DIR / "csp.txt").read_text().strip().replace("%SCRIPTS%", " ".join(hashes))   # the same policy fitness/build-app.mjs sets on the hosted pages
    return html.replace("__CSP__", policy)


def _inline(text: str, data: dict, token: str) -> str:
    return text.replace(token, json.dumps(data, separators=(",", ":")).replace("</", "<\\/"))


def ride_page(ride: dict | None = None) -> str:
    page = (SITE_DIR / "ride.html").read_text()
    page = (page.replace("/*__COMMON__*/", (SITE_DIR / "common.js").read_text())
                .replace("/*__STYLE__*/", (SITE_DIR / "style.css").read_text())
                .replace("/*__RIDE_STYLE__*/", (SITE_DIR / "ride.css").read_text())
                .replace("/*__RIDE_CORE__*/", (SITE_DIR / "ride-core.js").read_text())
                .replace("/*__RIDE_APP__*/", (SITE_DIR / "ride.js").read_text()))
    return csp(_inline(page, ride, "__RIDE_DATA__") if ride else page.replace("__RIDE_DATA__", ""))


def route_page() -> str:
    """The route planner: no data in it either; it reads what ride mode keeps on the phone, or a #z= link."""
    page = (SITE_DIR / "route.html").read_text()
    for token, name in (("/*__COMMON__*/", "common.js"), ("/*__STYLE__*/", "style.css"), ("/*__ROUTE_STYLE__*/", "route.css"),
                        ("/*__RIDE_CORE__*/", "ride-core.js"), ("/*__DIRT_CORE__*/", "dirt-core.js"), ("/*__HILL_CORE__*/", "hill-core.js"), ("/*__ROUTE_CORE__*/", "route-core.js"), ("/*__ROUTE_APP__*/", "route.js")):
        page = page.replace(token, (SITE_DIR / name).read_text())
    return csp(page)


def render_public_ride(out: Path | None = None) -> Path:
    """ride.html with no data in it, safe to host anywhere: it gets zones and sessions from the #z= link."""
    out = out or DIST_DIR / "public" / "ride.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(ride_page(None))
    return out


def app_files(out_dir: Path, pages: list[str]) -> None:
    """The manifest, icons and service worker that make a built folder installable (when it's served over HTTPS)."""
    shutil.copytree(SITE_DIR / "icons", out_dir / "icons", dirs_exist_ok=True)
    shutil.copytree(SITE_DIR / "fonts", out_dir / "fonts", dirs_exist_ok=True)   # Nimbus Sans L: Helvetica off Apple devices
    maplibre = SITE_DIR.parent.parent / "node_modules" / "maplibre-gl" / "dist"   # the map, when `npm ci` has run; else ride mode draws the route itself
    if (maplibre / "maplibre-gl.mjs").exists():
        (out_dir / "vendor").mkdir(exist_ok=True)
        for f in ("maplibre-gl.mjs", "maplibre-gl-worker.mjs", "maplibre-gl.css"):
            shutil.copy2(maplibre / f, out_dir / "vendor" / f)
    (out_dir / "manifest.webmanifest").write_text((SITE_DIR / "manifest.webmanifest").read_text())
    version = hashlib.sha256("".join((out_dir / p).read_text() for p in pages if (out_dir / p).exists()).encode()).hexdigest()[:10]
    (out_dir / "sw.js").write_text((SITE_DIR / "sw.js").read_text().replace("__VERSION__", version))


def render(data: dict, out: Path | None = None, cfg: dict | None = None) -> Path:
    out = out or DIST_DIR / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    ride_name = "ride.html" if out.name == "index.html" else f"{out.stem}-ride.html"
    route_name = "route.html" if out.name == "index.html" else f"{out.stem}-route.html"
    out.with_name(route_name).write_text(route_page())
    if data.get("ride"):
        out.with_name(ride_name).write_text(ride_page())   # data-free, like the hosted page: its plan rides in the link
        href = ride_link(cfg or {}, data["ride"], ride_name)
        data = {**data, "ride_href": href, "ride_qr": ride_qr(href)}
    if cfg:
        data = {**data, "phone_href": phone_link(cfg, data)}
        # the data file for the phone app's Import (and an optional copy where a phone can pick it up, e.g. iCloud Drive)
        blob = json.dumps(phone_data(data), separators=(",", ":"))
        out.with_name(f"{out.stem}-data.json" if out.name != "index.html" else "fitness-data.json").write_text(blob)
        export = cfg.get("app", {}).get("export_dir")
        if export:
            target = Path(export).expanduser()
            target.mkdir(parents=True, exist_ok=True)
            (target / "fitness-data.json").write_text(blob)
    html = (SITE_DIR / "index.html").read_text()
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = (html.replace("/*__COMMON__*/", (SITE_DIR / "common.js").read_text())
                .replace("/*__STYLE__*/", (SITE_DIR / "style.css").read_text())
                .replace("/*__SHELL__*/", (SITE_DIR / "shell.js").read_text())
                .replace("/*__APP__*/", (SITE_DIR / "app.js").read_text())
                .replace("__DATA__", payload))
    out.write_text(csp(html))
    app_files(out.parent, [out.name, ride_name, route_name])
    return out
