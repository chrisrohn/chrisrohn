"""The coach's review: the whole of your training against what the next race asks, in one list, worst first.

The plan says what to do today; this says whether the training as a whole is going the right way, from what you've
actually done: consistency, fitness against the target, how hard the hours are, the long ride against the race's
length, strength, how fresh the thresholds are that every number hangs on, and whether the watch is there to say when
to back off. Each line is `good`, `watch` or `fix`, with what to do about it. Nothing here changes the plan (plan.py
already absorbs it): it's the reasoning, checked against evidence.

- Intensity: most hours easy, a small share truly hard (Seiler 2010; Stöggl & Sperlich 2014). The middle is the trap:
  too hard to recover from, too easy to raise the ceiling. Counted from the rides' traces with your own threshold.
- Consistency: weeks ridden beat big weeks. Fitness decays with a six-week time constant, so a skipped fortnight costs
  about a quarter of it.
- Durability: a long ride of about 80% of the race's duration, reached 3–4 weeks before it, is what holds the last hour.
"""
from __future__ import annotations

import statistics
from datetime import date, timedelta

ORDER = {"fix": 0, "watch": 1, "good": 2}
EASY_BELOW, HARD_FROM = 0.90, 1.0        # of threshold heart rate: Z1–Z2 below, Z5 and up from; between is the middle


def _iso(d: date) -> str:
    return d.isoformat()


def _hm(hours: float) -> str:
    h, m = divmod(round(hours * 60), 60)
    return f"{h}h{m:02d}"


def _ride_weeks(acts: list[dict], today: date, n: int = 8) -> list[float]:
    """Riding hours of the last `n` seven-day blocks, the newest last (blocks, not calendar weeks: today's Tuesday isn't a bad week)."""
    out = [0.0] * n
    for a in acts:
        ago = (today - date.fromisoformat(a["start"][:10])).days
        if a.get("group") == "ride" and 0 <= ago < 7 * n:
            out[n - 1 - ago // 7] += a["moving_s"] / 3600
    return [round(x, 1) for x in out]


def intensity(acts: list[dict], traces: dict[str, dict], lthr: float, today: date, days: int = 42) -> dict | None:
    """Minutes easy / in the middle / hard over the last six weeks, by your own threshold heart rate."""
    since, m = _iso(today - timedelta(days=days)), [0, 0, 0]
    for a in acts:
        hr = (traces.get(a.get("id")) or {}).get("hr")
        if a.get("group") != "ride" or a["start"][:10] < since or a.get("race") or not hr:
            continue
        for h in hr:
            if h:
                m[0 if h < EASY_BELOW * lthr else 1 if h < HARD_FROM * lthr else 2] += 1
    total = sum(m)
    return {"easy": round(100 * m[0] / total), "middle": round(100 * m[1] / total), "hard": round(100 * m[2] / total), "minutes": total} if total >= 180 else None


def review(acts: list[dict], traces: dict[str, dict], days: dict[str, dict], load: dict[str, float], by_day: dict[str, dict], th: dict, plan: dict | None,
           variants: dict, habits: dict | None, commute: dict | None, cfg: dict, today: date, editions: dict | None = None) -> dict | None:
    if not acts or not plan:
        return None
    out: list[dict] = []

    def say(key: str, state: str, title: str, text: str) -> None:
        out.append({"key": key, "state": state, "title": title, "text": text})
    race, phase = plan["races"][0], plan["days"][0]["phase"]
    resting = phase in ("recovery", "taper", "race", "openers", "transition")

    # consistency
    weeks = _ride_weeks(acts, today)
    usual = statistics.median(weeks[:4]) if any(weeks[:4]) else 0.0
    recent = statistics.mean(weeks[-2:])
    ridden = sum(1 for w in weeks[-4:] if w >= 1.5)
    if resting:
        say("consistency", "good", "Consistency", f"{recent:.1f} h a week over the last two: a lighter stretch is what the {phase} phase is for.")
    elif usual >= 2 and recent < 0.5 * usual:
        say("consistency", "fix", "Consistency", f"{recent:.1f} h a week over the last two, against {usual:.1f} h a month before. Three short rides this week beat one big one: "
                                                 "the habit first, the hours follow.")
    elif ridden <= 2:
        say("consistency", "watch", "Consistency", f"{ridden} of the last 4 weeks had a real amount of riding. Every week counts more than any one week.")
    else:
        say("consistency", "good", "Consistency", f"{ridden} of the last 4 weeks ridden, {statistics.mean(weeks[-4:]):.1f} h a week.")

    # fitness against the race, and an honest time and distance
    now, ago = by_day.get(_iso(today), {}).get("ctl"), by_day.get(_iso(today - timedelta(days=42)), {}).get("ctl")
    if now is not None:
        pct = race["race_ctl"] / race["target_ctl"] if race.get("target_ctl") else 1
        moved = f", {'up' if now >= ago else 'down'} from {ago:.0f} six weeks ago" if ago is not None and abs(now - ago) >= 2 else ""
        shorter = [(o["label"], v) for o in race["options"] if (v := next((r for r in (variants.get(f"{race['name']}|{o['key']}") or {}).get("races", [])
                                                                              if r["name"] == race["name"]), None)) and v["km"] < race["km"]]
        fits = next((f" The {label} asks {v['target_ctl']} and gets {v['race_ctl']:.0f}." for label, v in shorter if v["race_ctl"] >= 0.9 * v["target_ctl"]), "") if pct < 0.95 else ""
        past = [e for e in (editions or {}).get(race["name"], []) if e.get("ctl")]
        best = max(past, key=lambda e: e["ctl"], default=None)      # your own starts: a target you've never been near isn't the only yardstick
        above = bool(best) and race["race_ctl"] >= 1.05 * best["ctl"]
        if best:
            fits += f" You've started it at {' and '.join(str(round(e['ctl'])) for e in past[-3:])} before" + (", so that would be your fittest start yet." if above else ".")
        say("fitness", "good" if pct >= 0.95 else "watch" if pct >= 0.8 or above else "fix", "Fitness for the race",
            f"Fitness is {now:.0f}{moved}. Following the plan lands {race['race_ctl']:.0f} on race morning, {round(pct * 100)}% of what the {race['label']} wants.{fits}")
    own = next((o.get("hours_from") for r in cfg["races"] if r["name"] == race["name"] for k, o in r["options"].items() if k == race["option"]), None)

    # the long ride against the race
    since = _iso(today - timedelta(days=42))
    longest = max((a["moving_s"] / 3600 for a in acts if a.get("group") == "ride" and a["start"][:10] >= since and not a.get("race")), default=0.0)
    booked = max((d["minutes"] / 60 for d in plan["days"] if d["race"] == race["name"] and d["role"] == "long"), default=0.0)
    share = booked / race["hours"] if race.get("hours") else 1
    took = f"about {_hm(race['hours'])}" + (f", from your last {own} finish{'es' if own != 1 else ''}" if own else ", from config.toml")
    say("long", "good" if share >= 0.75 else "watch" if share >= 0.55 else "fix", "Long ride",
        f"The race takes you {took}. Longest ride in six weeks: {_hm(longest)}; the plan builds to {_hm(booked)} ({round(share * 100)}% of it)."
        + ("" if share >= 0.75 else " Add 15 minutes to a long ride whenever one feels easy: durability is what the last hour runs on."))

    # how hard the hours are
    mix = intensity(acts, traces, th["lthr"], today)
    if mix:
        what = f"{mix['easy']}% easy, {mix['middle']}% in the middle, {mix['hard']}% hard over six weeks."
        if mix["middle"] > 35:
            say("intensity", "fix" if mix["middle"] > 50 else "watch", "Intensity", f"{what} That's a lot of middle: ride the easy days under {round(EASY_BELOW * th['lthr'])} bpm so the hard ones can be hard.")
        elif mix["hard"] < 3 and phase == "build":
            say("intensity", "watch", "Intensity", f"{what} Almost nothing at the top: the build's VO2 sessions are the ones to protect.")
        else:
            say("intensity", "good", "Intensity", f"{what} Easy enough to absorb, which is where endurance comes from.")

    # strength
    lifted = len({a["start"][:10] for a in acts if a.get("group") == "strength" and a["start"][:10] >= _iso(today - timedelta(days=56))})
    say("strength", "good" if lifted >= 8 else "watch" if lifted >= 4 else "fix", "Strength",
        f"{lifted} session{'s' if lifted != 1 else ''} logged in 8 weeks." + ("" if lifted >= 8 else
        " Two short ones a week through the winter are the best return on an hour you have off the bike. " + ("They start with learning the lifts; the weight comes after six. " if lifted < 6 else "")
        + "Log them on the watch or in Garmin Connect so they count."))

    # the numbers everything else hangs on
    learned = th.get("lthr_learned")
    power = max((a["start"][:10] for a in acts if a.get("group") == "ride" and a.get("np")), default=None)
    stale = power is None or (today - date.fromisoformat(power)).days > 120
    hr = f"Threshold heart rate {th['lthr']} bpm" + (f", from {learned['from']} ({learned['by']})" if learned else ", a guess from max heart rate" if "lthr" in th.get("estimated", []) else ", set in config.toml")
    if plan["days"][0]["indoor"] and th.get("ftp") and stale:
        say("thresholds", "watch", "Thresholds", f"{hr}. FTP {round(th['ftp'])} W hasn't seen a power ride in {(today - date.fromisoformat(power)).days if power else 120}+ days: "
                                                 "take the first weeks of ERG a notch down if they bite, and do the ramp test when the plan books it.")
    elif not learned and "lthr" in th.get("estimated", []):
        say("thresholds", "watch", "Thresholds", f"{hr}. Ride 30 minutes solo all-out once: the zones and every load number follow from it.")
    else:
        say("thresholds", "good", "Thresholds", f"{hr}" + (f"; FTP {round(th['ftp'])} W." if th.get("ftp") else "."))

    # is anything watching the recovery side
    nights = sum(1 for i in range(14) if ((days.get(_iso(today - timedelta(days=i))) or {}).get("sleep") or {}).get("total"))
    slept = [n["total"] / 3600 for i in range(14) if (n := (days.get(_iso(today - timedelta(days=i))) or {}).get("sleep")) and n.get("total")]
    need = cfg["athlete"]["sleep_need_hours"]
    if nights < 7:
        say("recovery", "watch" if nights else "fix", "Recovery", f"{nights} of the last 14 nights came from the watch, so readiness is {'patchy' if nights else 'blind'}. Wear it to bed; "
                                                                "on mornings without it, the 10-second check-in stands in.")
    else:
        avg = statistics.mean(slept)
        say("recovery", "good" if avg >= need - 0.75 else "watch", "Recovery", f"{nights} of 14 nights recorded, {avg:.1f} h average against {need:g} h needed."
            + ("" if avg >= need - 0.75 else " Sleep is the cheapest watts there are: half an hour earlier."))

    if commute and commute.get("ef_trend_pct") is not None and (commute.get("per_week_8") or 0) >= 0.5:
        t = commute["ef_trend_pct"]
        say("commute", "good" if t > -3 else "watch", "Aerobic trend", f"Speed per heartbeat on the commute is {'up' if t >= 0 else 'down'} {abs(t):g}% over the last six rides"
            + (": the engine is growing." if t >= 1.5 else ": holding." if t > -3 else ": fatigue, wind or time off. Look at it again in two weeks."))

    out.sort(key=lambda x: ORDER[x["state"]])
    top = next((x for x in out if x["state"] != "good"), None)
    good = sum(1 for x in out if x["state"] == "good")
    return {"items": out, "good": good, "of": len(out), "top": top["key"] if top else None, "weeks": weeks, "mix": mix,
            "headline": f"First thing to fix: {top['title'].lower()}." if top and top["state"] == "fix" else f"On track, with an eye on {top['title'].lower()}." if top else "Everything that matters is on track."}
