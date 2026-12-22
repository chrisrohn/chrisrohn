"""Activity normalization shared by the Garmin and Strava importers, and the merge of the two feeds."""
from __future__ import annotations

import bisect
from datetime import date, datetime, timedelta

# Garmin typeKey and Strava sport_type → (group, off-road). Groups drive the weekly-volume chart and the
# duration-only load estimate; off-road marks the rides that look like Iceman (sand, two-track, singletrack).
SPORTS: dict[str, tuple[str, bool]] = {
    # Garmin
    "cycling": ("ride", False), "road_biking": ("ride", False), "mountain_biking": ("ride", True), "gravel_cycling": ("ride", True),
    "cyclocross": ("ride", True), "indoor_cycling": ("ride", False), "virtual_ride": ("ride", False), "e_bike_mountain": ("ride", True),
    "e_bike_fitness": ("ride", False), "bmx": ("ride", True), "track_cycling": ("ride", False),
    "running": ("run", False), "trail_running": ("run", True), "treadmill_running": ("run", False), "track_running": ("run", False),
    "virtual_run": ("run", False), "walking": ("walk", False), "hiking": ("walk", True), "casual_walking": ("walk", False),
    "speed_walking": ("walk", False), "strength_training": ("strength", False), "indoor_cardio": ("other", False), "yoga": ("other", False),
    "lap_swimming": ("swim", False), "open_water_swimming": ("swim", False), "resort_skiing_snowboarding_ws": ("other", False),
    "cross_country_skiing_ws": ("other", True), "skate_skiing_ws": ("other", True), "backcountry_skiing_snowboarding_ws": ("other", True),
    # Strava
    "Ride": ("ride", False), "MountainBikeRide": ("ride", True), "GravelRide": ("ride", True), "VirtualRide": ("ride", False),
    "EBikeRide": ("ride", False), "EMountainBikeRide": ("ride", True), "Velomobile": ("ride", False), "Handcycle": ("ride", False),
    "Run": ("run", False), "TrailRun": ("run", True), "VirtualRun": ("run", False), "Walk": ("walk", False), "Hike": ("walk", True),
    "WeightTraining": ("strength", False), "Workout": ("other", False), "Crossfit": ("strength", False), "Yoga": ("other", False),
    "Swim": ("swim", False), "NordicSki": ("other", True), "BackcountrySki": ("other", True), "AlpineSki": ("other", False),
    "Snowshoe": ("walk", True), "Rowing": ("other", False), "Elliptical": ("other", False), "StairStepper": ("other", False),
    # Strava bulk-export CSV names
    "Mountain Bike Ride": ("ride", True), "Gravel Ride": ("ride", True), "Virtual Ride": ("ride", False), "E-Bike Ride": ("ride", False),
    "Trail Run": ("run", True), "Virtual Run": ("run", False), "Weight Training": ("strength", False), "Nordic Ski": ("other", True),
}


def classify(kind: str) -> tuple[str, bool]:
    if kind in SPORTS:
        return SPORTS[kind]
    low = kind.lower()
    for word, group in (("bik", "ride"), ("ride", "ride"), ("cycl", "ride"), ("run", "run"), ("walk", "walk"), ("hik", "walk"), ("swim", "swim")):
        if word in low:
            return group, any(w in low for w in ("mountain", "gravel", "trail", "cross"))
    return "other", False


INDOOR_KINDS = {"virtual_ride", "indoor_cycling", "VirtualRide", "Virtual Ride", "treadmill_running", "VirtualRun", "Virtual Run", "indoor_cardio",
                "indoor_rowing", "Elliptical", "StairStepper"}
INDOOR_APPS = ("zwift", "mywoosh", "trainerroad", "rouvy", "wahoo systm", "fulgaz")


def activity(*, id: str, source: str, start: datetime, kind: str, name: str = "", duration_s: float = 0, moving_s: float | None = None,
             distance_m: float | None = None, elev_m: float | None = None, avg_hr: float | None = None, max_hr: float | None = None,
             avg_power: float | None = None, np: float | None = None, kj: float | None = None, calories: float | None = None,
             **extra) -> dict:
    group, offroad = classify(kind)
    trainer = extra.pop("trainer", None)
    indoor = bool(trainer) or kind in INDOOR_KINDS or any(app in (name or "").lower() for app in INDOOR_APPS)
    return {
        "id": id, "source": source, "start": start.replace(microsecond=0, tzinfo=None).isoformat(), "kind": kind, "group": group, "offroad": offroad and not indoor, "indoor": indoor,
        "name": name, "duration_s": float(duration_s or 0), "moving_s": float(moving_s or duration_s or 0), "distance_m": distance_m or 0.0,
        "elev_m": elev_m or 0.0, "avg_hr": avg_hr or None, "max_hr": max_hr or None, "avg_power": avg_power or None, "np": np or None,
        "kj": kj or None, "calories": calories or None, **{k: v for k, v in extra.items() if v is not None},
    }


def real(a: dict) -> bool:
    """False for what isn't training: the watch's "incident detected" marker (a slice of a ride that's already there),
    and a recording left running in the car (over 40 km/h on average for 5 km or more)."""
    if a.get("kind") == "incident_detected":
        return False
    moving = a.get("moving_s") or a.get("duration_s") or 0
    return not (a.get("group") == "ride" and not a.get("indoor") and (a.get("distance_m") or 0) >= 5000 and moving > 0
                and a["distance_m"] / moving > 40 / 3.6)


def merge(acts: list[dict]) -> list[dict]:
    """One row per real-world session, however many copies arrive. The same ride can come from the watch, from the
    phone (ride mode, and its upload to Garmin Connect), from Zwift / MyWoosh, from Strava's API and from Strava's
    account export. Two records are one session when

    - they start within 10 minutes of each other and last within 25% of each other, or
    - they're the same sport and half or more of the shorter one lies inside the longer: nobody rides two bikes at once,
      so a phone left running at work, or one that stopped early, is still the ride the watch recorded.

    Start times are compared in UTC when both copies carry it (Strava's export is in UTC, Garmin's local start is
    wherever you rode, so a ride out of town still matches); otherwise on the local clock. The watch's Garmin record
    wins (heart rate, zones, training effect) and borrows what only the others have: power, a better name, the
    indoor and commute flags. Between two Garmin records the one that wasn't left running wins, then the longer ride."""
    def left_running(a: dict) -> bool:
        return a["duration_s"] > 1.5 * (a.get("moving_s") or a["duration_s"]) + 600

    rank = sorted((a for a in acts if real(a)),
                  key=lambda a: (a["source"] != "garmin", not a.get("avg_hr"), left_running(a), -round((a.get("distance_m") or 0) / 1000), a["start"], a["id"]))
    kept: list[dict] = []
    by_utc: list[tuple[datetime, int]] = []
    by_local: list[tuple[datetime, int]] = []
    window = timedelta(minutes=10)
    by_day: dict[date, list[int]] = {}

    def near(index: list[tuple[datetime, int]], t: datetime) -> list[int]:
        lo = bisect.bisect_left(index, (t - window, -1))
        hi = bisect.bisect_right(index, (t + window, len(kept)))
        return [i for _, i in index[lo:hi]]

    for a in rank:
        utc = _utc(a)
        local = datetime.fromisoformat(a["start"])
        candidates = near(by_utc, utc) if utc else []
        # the local clock only decides between copies that don't both know their UTC start
        candidates += [i for i in near(by_local, local) if not (utc and _utc(kept[i]))]
        twin = next((kept[i] for i in candidates if _close(kept[i]["duration_s"], a["duration_s"])), None)
        if twin is None and a["group"] == "ride":
            around = [i for off in (-1, 0, 1) for i in by_day.get(local.date() + timedelta(days=off), [])]
            best = max(around, key=lambda i: _overlap(kept[i], a), default=None)
            twin = kept[best] if best is not None and _overlap(kept[best], a) >= 0.5 else None
        if twin is None:
            kept.append(dict(a))
            if utc:
                bisect.insort(by_utc, (utc, len(kept) - 1))
            bisect.insort(by_local, (local, len(kept) - 1))
            if a["group"] == "ride":
                by_day.setdefault(local.date(), []).append(len(kept) - 1)
            continue
        _fold(twin, a)
    return sorted(kept, key=lambda a: a["start"])


def _overlap(a: dict, b: dict) -> float:
    """The share of the shorter record that lies inside the other: on UTC when both know it, else on the local clock."""
    ua, ub = _utc(a), _utc(b)
    sa, sb = (ua, ub) if ua and ub else (datetime.fromisoformat(a["start"]), datetime.fromisoformat(b["start"]))
    shorter = min(a["duration_s"], b["duration_s"])
    if shorter < 60:
        return 0.0
    shared = (min(sa + timedelta(seconds=a["duration_s"]), sb + timedelta(seconds=b["duration_s"])) - max(sa, sb)).total_seconds()
    return max(0.0, shared) / shorter


def _utc(a: dict) -> datetime | None:
    return datetime.fromisoformat(a["start_utc"]) if a.get("start_utc") else None


def _fold(twin: dict, a: dict) -> None:
    """`a` is another copy of `twin`'s session: keep twin, take what only `a` has."""
    twin.setdefault("links", {})[a["source"]] = a["id"]
    twin.setdefault("copies", []).append(a["id"])        # every copy, two from one source included
    if a.get("commute"):
        twin["commute"] = True
    for key in ("avg_power", "np", "kj", "suffer_score", "avg_hr", "max_hr", "hr_zones", "distance_m", "elev_m"):
        if not twin.get(key) and a.get(key):
            twin[key] = a[key]
    if twin["name"] in ("", None) or twin["name"].endswith((" Cycling", " Mountain Biking", " Riding", " Running", "Indoor Cycling", "Virtual Cycling")):
        twin["name"] = a["name"] or twin["name"]
    if a.get("offroad") and not twin.get("offroad") and not twin.get("indoor"):
        twin["offroad"] = True
    if a.get("indoor") and not twin.get("indoor"):   # a watch-recorded "cycling" that Zwift / MyWoosh also uploaded
        twin["indoor"], twin["offroad"] = True, False


def _close(a: float, b: float) -> bool:
    return max(a, b) == 0 or abs(a - b) / max(a, b) <= 0.25
