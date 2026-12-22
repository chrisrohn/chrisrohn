"""The sync that runs in GitHub Actions, so nothing has to run on a computer of yours.

`.github/workflows/fitness-sync.yml` (called on a schedule from a private repository of yours) runs
`python -m fitness cloud` and keeps everything between runs on that repository's `state` branch:

- `state.enc`: the SQLite store and the Garmin / Strava sign-ins, encrypted by the workflow with STATE_KEY;
- `fitness-data.json`: the dashboard's numbers, which the phone app downloads with its own token;
- `status.json`: whether each service is connected, when the last sync ran, and what went wrong if anything did.

Garmin signs in with GARMIN_EMAIL / GARMIN_PASSWORD whenever its saved session is missing or stale. With two-step
verification on, Garmin emails a code: the app hands it back by starting a run named "garmin-code 123456", which
this run watches for (its token can read the repository's runs, and a run's name is all it needs).
Strava connects once through its own authorize page, which redirects to the app with a code; the app starts a
"connect-strava" run carrying it, and this trades it for tokens.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

from fitness import bike, build, config, feel, rides, venue
from fitness.store import Store

CODE_WAIT_S = 600          # how long a sign-in waits for the code Garmin emailed
DATA_FILE, STATUS_FILE = "fitness-data.json", "status.json"


def _gh(path: str) -> dict:
    """GitHub's REST API for this repository, with the workflow's own token."""
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    req = Request(f"{api}/repos/{os.environ['GITHUB_REPOSITORY']}{path}", headers={
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"})
    with urlopen(req, timeout=30) as r:
        return json.load(r)


def workflow_file() -> str:
    """The calling workflow's file name (GITHUB_WORKFLOW_REF is owner/repo/.github/workflows/<file>@ref)."""
    m = re.search(r"/workflows/([^@/]+)@", os.environ.get("GITHUB_WORKFLOW_REF", ""))
    return m[1] if m else "training.yml"


def wait_for_code(workflow: str, since: datetime, timeout: float = CODE_WAIT_S, poll: float = 5,
                  fetch: Callable[[str], dict] = _gh, sleep: Callable[[float], None] = time.sleep) -> str:
    """The code the phone sent back as a run named "garmin-code 123456", started after `since`."""
    print("::notice::Garmin emailed you a sign-in code: enter it in the app (or run this workflow with action garmin-code).")
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for run in fetch(f"/actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=20").get("workflow_runs", []):
            m = re.fullmatch(r"garmin-code\s+(\d{4,10})", (run.get("display_title") or "").strip())
            if m and datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) >= since:
                return m[1]
        sleep(poll)
    raise TimeoutError("no sign-in code arrived within 10 minutes")


def import_inbox(inbox: Path | None, store: Store, tz: str) -> dict | None:
    """Strava's account export, uploaded to the private repository's strava/ folder: the activities.csv from it (or the
    whole zip, if it's small enough to upload). Each distinct file is imported once; what was imported is remembered
    in the store, so the status can say so after the file is gone."""
    from fitness import strava

    done = json.loads(store.get("strava_export") or "null") or {"shas": []}
    files = sorted([*inbox.glob("strava/*.csv"), *inbox.glob("strava/*.zip")]) if inbox and inbox.is_dir() else []
    for f in files:
        sha = hashlib.sha256(f.read_bytes()).hexdigest()
        if sha in done["shas"]:
            continue
        if f.suffix == ".csv":
            rows = strava.parse_export(f.read_text(encoding="utf-8-sig"), tz)
            for act, raw in rows:
                store.put_activity(act, raw)
            n = len(rows)
        else:
            n = strava.import_export(f, store, tz)
        done = {"shas": [*done["shas"], sha], "file": f.name, "rows": n,
                "at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")}
        store.set("strava_export", json.dumps(done))
        store.commit()
        print(f"Strava export: {n} activities from {f.name}")
    return done if done.get("file") else None


# ── the morning notification (webpush.py) ──────────────────────────────────────────────────────────────

MORNING = (5, 11)        # local hours the day's first notification may go out in (once last night's data is in, or from 9)
RECAP_HOURS = (17, 22)   # Sunday evening: the week's recap, once
UPDATES_UNTIL = 17       # a call that changes later (the forecast turned, the afternoon's ride-home check) gets one update before this hour


def _vapid(store: Store) -> dict:
    keys = json.loads(store.get("vapid") or "null")
    if not keys:
        from fitness import webpush
        keys = webpush.new_keys()
        store.set("vapid", json.dumps(keys))
    return keys


def subscribe(store: Store, code: str) -> None:
    """A "push-subscribe" run: the app's subscription (base64url JSON) joins the list (at most five devices)."""
    from fitness import webpush
    sub = json.loads(webpush.unb64u(code.strip()))
    if not (str(sub.get("endpoint", "")).startswith("https://") and sub.get("keys", {}).get("p256dh") and sub["keys"].get("auth")):
        raise ValueError("that isn't a push subscription")
    subs = [x for x in json.loads(store.get("push_subs") or "[]") if x["endpoint"] != sub["endpoint"]]
    store.set("push_subs", json.dumps([*subs, {"endpoint": sub["endpoint"], "keys": sub["keys"]}][-5:]))


def message(data: dict, test: bool = False) -> dict:
    """The notification: the call as the title; readiness, the weather and the first line of the detail as the body."""
    now = data["now"]
    rec = now["recommendation"]
    bits = [f"Readiness {now['readiness']['score']}" if now.get("readiness") else None,
            (now.get("weather") or {}).get("summary"), rec["detail"].split(". ")[0].rstrip("."), _lift(data)]
    body = " · ".join(b for b in bits if b)
    return {"title": ("Test · " if test else "") + rec["title"], "body": body[:230], "tag": "today", "url": "./?source=push#today"}


def _lift(data: dict) -> str | None:
    """Today's strength session, when the plan has one and the morning hasn't eased the day below it."""
    day = ((data.get("plan") or {}).get("days") or [None])[0]
    lift = (day or {}).get("strength")
    if not lift or data["now"]["recommendation"].get("level") in ("rest", "easy") and day.get("level") not in ("rest", "easy"):
        return None
    return f"+ {lift['title']} after"


def notify(store: Store, data: dict, now: datetime, action: str, send: Callable | None = None) -> dict:
    """Send the morning notification when it's due (or a test), and say what happened for status.json."""
    from fitness import webpush
    send = send or webpush.send
    keys = _vapid(store)
    subs = json.loads(store.get("push_subs") or "[]")
    sent = json.loads(store.get("push_sent") or "{}")
    out = {"key": keys["public"], "devices": len(subs), "last": sent.get("at")}
    if not subs or not data:
        return out
    msg, t = message(data, test=action in ("push-test", "push-subscribe")), data["today"]
    due = action in ("push-test", "push-subscribe")
    if not due and MORNING[0] <= now.hour < MORNING[1] and sent.get("date") != t:
        due = bool(data["now"].get("readiness") or data["now"].get("last_night")) or now.hour >= 9
    update = (not due and sent.get("date") == t and sent.get("title") != msg["title"] and not sent.get("updated")
              and MORNING[0] <= now.hour < UPDATES_UNTIL)
    if update:
        msg["title"], due = "Update · " + msg["title"], True
    recap = data.get("recap")
    if not due and recap and now.weekday() == 6 and RECAP_HOURS[0] <= now.hour < RECAP_HOURS[1] and sent.get("recap") != recap["week"]:
        msg, due = {"title": recap["title"], "body": recap["body"][:230], "tag": "recap", "url": "./?source=push#season"}, True
        sent = {**sent, "recap": recap["week"]}
        store.set("push_sent", json.dumps(sent))
        action = "recap"
    if not due:
        return out
    kept, delivered = [], 0
    for sub in subs:
        code = send(sub, msg, keys["private"])
        delivered += 200 <= code < 300
        if code not in (404, 410):          # gone: the browser dropped the subscription
            kept.append(sub)
    store.set("push_subs", json.dumps(kept))
    if action not in ("push-test", "push-subscribe", "recap"):
        at = now.isoformat(timespec="minutes")
        sent = {**sent, "updated": True, "at": at} if update else {"date": t, "title": msg["title"], "at": at}
        store.set("push_sent", json.dumps(sent))
    print(f"Notification: delivered to {delivered} of {len(subs)} device(s)")
    return {**out, "devices": len(kept), "last": sent.get("at"), "delivered": delivered}


RACE_HOURS = (7, 21)     # race-forecast notices go out between these hours; the eve's brief from 17, race morning's from 5
RACE_NOTICE_DAYS = 16    # how far out the venue forecast reaches


def race_message(r: dict, kind: str) -> dict:
    """A race notice: the wave and gun, the weather while you race, what it picks, and the pressures."""
    c, short = r["conditions"], r["name"].replace("Bell's ", "").replace(" Cometh Challenge", "")
    labels = [x["label"].lower() for x in r["playbook"] if x["picked"]]
    title = {"new": f"{short}: the race forecast is in", "changed": f"{short}: the forecast changed",
             "eve": f"{short} tomorrow · {'wave ' + str(r['wave']) + ', ' if r['wave'] else ''}{r['start']}",
             "morning": f"{short} today · {'wave ' + str(r['wave']) + ', ' if r['wave'] else ''}{r['start']}"}[kind]
    first_kit = c["wear"][0].split(": ", 1)[-1]
    bits = [c["windows"]["race"], " and ".join(labels[:3]).capitalize(), f"Wear {first_kit[0].lower() + first_kit[1:]}",
            f"Tires {c['tires']['front']:g}/{c['tires']['rear']:g} psi" if c["tires"]["front"] else None]
    if kind == "eve":
        bits.insert(0, f"Up at {r['timeline'][0]['at']}")
    return {"title": title, "body": " · ".join(b for b in bits if b)[:230], "tag": f"race-{kind}", "url": "./?source=push#race"}


def race_notify(store: Store, data: dict, now: datetime, send: Callable | None = None) -> list[str]:
    """Race notices, each at most once: when the venue forecast first arrives, when it changes what to do (a new case,
    a 3 °C swing, a different sky), the evening before, and race morning. Needs the venue forecast."""
    from fitness import webpush
    subs = json.loads(store.get("push_subs") or "[]")
    if not subs or not data:
        return []
    send = send or webpush.send
    keys, sent, out = _vapid(store), json.loads(store.get("race_push") or "{}"), []
    for r in data.get("race_day") or []:
        c = r.get("conditions")
        if not c or c["where"] != "venue" or r["days_out"] > RACE_NOTICE_DAYS:
            continue
        key = f"{r['name']}|{r['date']}"
        mine = sent.get(key, {})
        kind = None
        if r["days_out"] == 0 and now.hour >= 5 and not mine.get("morning"):
            kind = "morning"
        elif r["days_out"] == 1 and 17 <= now.hour < RACE_HOURS[1] and not mine.get("eve"):
            kind = "eve"
        elif RACE_HOURS[0] <= now.hour < RACE_HOURS[1] and r["days_out"] >= 1:
            if not mine.get("sig"):
                kind = "new"
            elif mine["sig"] != c["sig"] and mine.get("day") != data["today"]:
                kind = "changed"
        if not kind:
            continue
        msg = race_message(r, kind)
        for sub in subs:
            send(sub, msg, keys["private"])
        mine = {**mine, "sig": c["sig"], "day": data["today"], **({kind: True} if kind in ("eve", "morning") else {})}
        sent[key] = mine
        out.append(kind)
    if out:
        store.set("race_push", json.dumps(sent))
        print(f"Race notices: {', '.join(out)}")
    return out


def _why(e: BaseException) -> str:
    text = str(e).strip() or type(e).__name__
    return text.splitlines()[0][:300]


def run(cfg: dict, action: str = "sync", code: str = "", out: Path = Path("."), today: date | None = None,
        prompt_code: Callable[[], str] | None = None, inbox: Path | None = None) -> dict:
    """Connect (if asked), import an uploaded Strava export, sync both services, and write fitness-data.json +
    status.json into `out`."""
    from fitness import garmin, strava

    os.environ["TZ"] = cfg["athlete"]["timezone"]   # "today" is your day, not the runner's UTC one
    time.tzset()
    started = datetime.now(UTC).replace(microsecond=0)
    tokens = config.DATA_DIR / "garmin"
    cfg = {**cfg, "sync": {**cfg["sync"], "garmin_tokens": str(tokens)}}
    out.mkdir(parents=True, exist_ok=True)
    errors: dict[str, str] = {}

    if action == "push-subscribe" and code:
        with Store(config.DB_PATH) as store:
            try:
                subscribe(store, code)
            except Exception as e:
                errors["push"] = f"notifications couldn't be turned on: {_why(e)}"

    if action == "connect-strava":
        try:
            if not code:
                raise SystemExit("no authorization code came with the request")
            strava.exchange(os.environ.get("STRAVA_CLIENT_ID", ""), os.environ.get("STRAVA_CLIENT_SECRET", ""), code)
        except (SystemExit, Exception) as e:   # every failure ends up in status.json, for the app to show
            errors["strava"] = _why(e)

    # whether the sign-in secrets are set, without the password's value going anywhere near what's printed or saved
    has_login = all(os.environ.get(name) for name in ("GARMIN_EMAIL", "GARMIN_PASSWORD"))
    export = None
    with Store(config.DB_PATH) as store:
        try:
            export = import_inbox(inbox, store, cfg["athlete"]["timezone"])
        except Exception as e:
            errors["strava"] = f"the uploaded export couldn't be read: {_why(e)}"
        if has_login or (tokens / "garmin_tokens.json").exists():
            try:
                garmin.sync(cfg, store, prompt_mfa=prompt_code or (lambda: wait_for_code(workflow_file(), started)))
            except (SystemExit, Exception) as e:
                errors["garmin"] = _why(e)
        elif action == "connect-garmin":
            errors["garmin"] = "add GARMIN_EMAIL and GARMIN_PASSWORD to the repository's Actions secrets"
        if config.STRAVA_TOKEN.exists() and "strava" not in errors:
            try:
                strava.sync(store)
            except (SystemExit, Exception) as e:
                errors["strava"] = _why(e)
        days, acts = store.days(), store.activities()
        profile = {**(json.loads(store.get("profile") or "null") or {}), "weigh_ins": json.loads(store.get("weigh_ins") or "[]")}
        if action == "service" and code.startswith("feel:"):   # the app's check-in and ride ratings ride a service run
            try:
                print(f"Feel: {feel.save(store, code, today or date.today())} saved")
            except Exception as e:
                errors["feel"] = f"your check-in wasn't saved: {_why(e)}"
        elif action == "service" and code.startswith(venue.PREFIX):   # the app's trainer / outside switch
            try:
                print(f"Riding {venue.save(store, code, today or date.today())}")
            except Exception as e:
                errors["venue"] = f"your trainer / outside choice wasn't saved: {_why(e)}"
        elif action == "service" and code.startswith(rides.PREFIX):   # a ride recorded in ride mode
            try:
                print(f"Ride: {rides.save(store, code)} saved")
            except Exception as e:
                errors["ride"] = f"the ride from the phone wasn't saved: {_why(e)}"
        elif action == "service" and code:
            try:
                print(f"Bike: {bike.log(store, code, datetime.now(), (profile or {}).get('weight_kg'))} logged")
            except Exception as e:
                errors["bike"] = f"that bike job wasn't logged: {_why(e)}"
        try:   # the phone's rides: power onto the watch's copy, and up to Garmin Connect when the watch missed one
            if rides.reconcile(store):
                print("Ride: the phone's power added to the watch's record")
            if cfg["sync"].get("upload_phone_rides", True) and "garmin" not in errors and (tokens / "garmin_tokens.json").exists():
                for name in rides.upload_pending(store, datetime.now(), lambda path: garmin.upload(cfg, path),
                                                 timedelta(minutes=cfg["sync"].get("upload_wait_min", 0))):
                    print(f"Ride: {name} uploaded to Garmin Connect")
        except Exception as e:   # never fails the sync
            errors.setdefault("ride", f"the phone's rides: {_why(e)}")
        ride_ids, ride_uploads = rides.recent_ids(store), rides.uploads(store)
        felt = feel.load(store, today or date.today())
        cfg = {**cfg, "venue": venue.load(store, today or date.today())}
        bike_state = bike.state(store, today or date.today())
        traces = store.prefixed("stream:")
        try:
            forecast = build.forecast_for(store, cfg, today or date.today(), datetime.now())
        except Exception as e:   # the day's call still works without the weather
            forecast = None
            print(f"Weather: skipped ({_why(e)})")
        try:
            race_weather = build.race_forecasts(store, cfg, today or date.today(), datetime.now())
        except Exception as e:   # race day falls back to the home forecast
            race_weather = None
            print(f"Race weather: skipped ({_why(e)})")

    data = None
    if days or acts:
        try:
            data = build.assemble(cfg, days, acts, today or date.today(), profile, weather=forecast, bike_state=bike_state, traces=traces, felt=felt,
                                  race_weather=race_weather)
            (out / DATA_FILE).write_text(json.dumps(build.phone_data(data), separators=(",", ":")))
        except Exception as e:
            errors["build"] = _why(e)
    push = None
    try:
        with Store(config.DB_PATH) as store:
            push = notify(store, data, datetime.now(), action)
            if action not in ("push-test", "push-subscribe"):
                race_notify(store, data, datetime.now())
    except Exception as e:   # a notification problem never fails the sync
        errors.setdefault("push", f"the notification didn't go out: {_why(e)}")

    status = {
        "synced": started.isoformat().replace("+00:00", "Z"),
        "action": action,
        "ok": not errors,
        "garmin": {"connected": (tokens / "garmin_tokens.json").exists(), "days": len(days),
                   "last": max(days) if days else None, "error": errors.get("garmin")},
        "strava": {"connected": config.STRAVA_TOKEN.exists(), "client_id": os.environ.get("STRAVA_CLIENT_ID") or None,
                   "activities": sum(1 for a in acts if str(a.get("id", "")).startswith("strava:")),
                   "export": {k: export[k] for k in ("file", "rows", "at")} if export else None, "error": errors.get("strava")},
        "push": {**(push or {}), "error": errors.get("push")},
        "bike": {"error": errors.get("bike")},
        "feel": {"error": errors.get("feel")},
        "venue": {"error": errors.get("venue")},
        "ride": {"error": errors.get("ride")},
        "rides": ride_ids, "uploads": ride_uploads,
        "error": errors.get("build"),
    }
    (out / STATUS_FILE).write_text(json.dumps(status, indent=2))
    for where, why in errors.items():
        print(f"::error title={where}::{why}")
    return status
