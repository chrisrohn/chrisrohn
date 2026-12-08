"""Assemble the daily feed: run sources → merge → score → resolve → write site/data/feed.json + feed.xml + history.

The list is built from the current timeframe first (`ranking.fresh_days`): releases and sightings dated within it,
and undated releases from this year. The best older releases the artist-watch sources found (back to
`backfill.years`) then join it: `backfill.min` of them every day they exist, and more up to `backfill.max` when the
current timeframe leaves fewer than `backfill.target` unrated cards — each marked as backfill and filed into its
own year. Nothing that ranks below the score floor is ever used to fill.

Acts take turns (rotation.py): each act puts at most `rotation.per_artist` songs in a day, and once you have rated
one of its songs the rest wait a cooldown scaled by how often you keep that act — so the places go to acts that have
not had a turn lately instead of the same names day after day. A new release never waits, and a day that runs short
of `rotation.min_cards` takes the best waiting songs back early.

Every card plays: a song is a card only once it has its YouTube Music audio track (`resolve.is_audio`). A song with
no match, a video-only match, or an upload whose kind is not known yet is left out of the day and tried again on a
later build (the resolver retries misses after `resolve.retry_misses_days`, re-asks video hits for their audio side
every `resolve.audio_recheck_days`, and labels unknown uploads a batch a run).

The candidates are chosen with the resolver's cache in hand (`resolve.cached_states`, no requests): an item whose
cached match is already in a playlist is hidden before it takes a slot, and the day's current slots
(`ranking.max_items` plus `ranking.candidate_slack`) and older slots (`backfill.candidates`) count only items that
can become cards today — a cached audio hit, or an item that still needs a lookup. Items the cache already knows
cannot be cards today (a video with no audio side yet, a miss not yet due for a retry) ride along outside the count
for their heals and retries, so the lookup budget is spent on songs that can join the day rather than on re-reading
yesterday's answers.

The build is bounded: `budget_minutes` (the daily job's, see cli.py) is split between fetching the sources and
resolving what they found, so the job commits a feed instead of being killed at its timeout. Of the resolving share,
YouTube lookups get `resolve.youtube_share` before the year lookups take the rest. Every slow loop keeps a cursor or
a cache, so whatever a run does not reach is simply the next run's work.
"""
from __future__ import annotations

import hashlib
import html
from datetime import date, timedelta

from . import carryover, newcomers
from . import model as keep_model
from .history import StationHistory
from .learn import learn_from_history, load_ratings, merge_ratings, public_summary, wrong_videos
from .models import Item
from .profile import find_duplicates, load_profile
from .resolve import AUDIO, LOOKUP, audio_summary, cached_states, collapse_shared_videos, drop_by_length, is_audio, resolve_all, video_summary
from .rotation import Rotation
from .score import dedupe, diversify, score_items
from .sources import run_sources
from .unavailable import build_report as unavailable_report
from .util import DATA_DIR, SITE_DATA_DIR, Deadline, Http, backfill_years, log, read_json, safe_url, utcnow, write_json
from .years import annotate_duplicate_years, known_years, prewarm, verify_years

FEED_PATH = SITE_DATA_DIR / "feed.json"
STATE_PATH = DATA_DIR / "state.json"
DAILY_QUOTA = 60000   # YouTube Data API units a day granted to the project (config youtube.daily_quota overrides)


def build_feed(cfg: dict, *, budget_minutes: float | None = None) -> dict:
    job = Deadline(budget_minutes)
    http = Http("sources", ttl_hours=20)
    profile = load_profile()
    # the site's own ratings (data/ratings.json, pushed from the browser): every skip the curator made, including
    # the free local ones the playlists never see, and keeps the playlist scan has not caught up with yet
    ratings = load_ratings()
    # cards flagged as the wrong video: the resolver looks for another upload of those tracks (never that one again)
    profile["wrong_videos"] = wrong_videos(ratings)
    if ratings:
        merged = merge_ratings(profile.setdefault("saved", {}), ratings)
        log.info("ratings file: %d decisions (%d down, %d wrong video), %d new to the profile", len(ratings), sum(1 for r in ratings.values() if r.get("decision") == "down"),
                 len(profile["wrong_videos"]), merged)
    # keep rates per source / tag / artist from what earlier feeds showed and what reached the playlists (quota-free)
    profile["learned"] = learn_from_history(profile, cfg, SITE_DATA_DIR / "history")
    # the station's whole Last.fm history: how often each act has been played, ever (history.py); scoring rewards the
    # acts it plays and holds back the ones it never has
    profile["history"] = StationHistory.load(reference=int((cfg.get("profile") or {}).get("history_reference_plays", 500)))
    # the keep model: how likely each card is to be kept, fitted on every rated card and tested on the newest of them
    # before it is trusted (model.py). None when it has not earned its place today; the score then ranks, as before
    try:
        profile["model"] = keep_model.train(cfg, profile, ratings, SITE_DATA_DIR / "history")
    except Exception as exc:  # noqa: BLE001 — a model that cannot be fitted must never cost the day its feed
        log.exception("keep model: training failed (%s); ranking by the score", exc)
        profile["model"] = None
    state = read_json(STATE_PATH, {"first_seen": {}})
    first_seen: dict[str, str] = state.setdefault("first_seen", {})

    # fetching gets its own budget, and never more than half of what the job has left: resolution is what turns a
    # sighting into a card that can be played and filed, so it must not be squeezed out by a slow catalogue day
    src_minutes = float((cfg.get("sources") or {}).get("time_budget_minutes") or 0) or None
    if budget_minutes is not None:
        src_minutes = min(src_minutes or budget_minutes, budget_minutes / 2)
    raw = [i.normalize_credit() for i in run_sources(cfg, profile, http, Deadline(src_minutes))]
    items = dedupe(raw)
    _clean_tags(items, profile)
    log.info("%d raw sightings → %d unique items", len(raw), len(items))

    rcfg = cfg["ranking"]
    rescfg = cfg.get("resolve") or {}
    resolve_minutes = float(rescfg.get("time_budget_minutes") or 0) or None
    if budget_minutes is not None:      # …and what is left of the job's own budget, whichever is less
        resolve_minutes = min(resolve_minutes or job.remaining_minutes, job.remaining_minutes)
    # the Cleanup tab's reports (streamable counterparts, the audio side of video rows, the verified year of songs
    # filed twice) get a slice of their own off the end: run last on what the feed left, they got none from
    # 2026-10-29 to 2026-11-19 (the year lookups always ran the window out) and auto-clean had nothing new to fix
    cleanup_minutes = max(0.0, float(rescfg.get("cleanup_minutes", 7) or 0))
    if resolve_minutes and cleanup_minutes:
        cleanup_minutes = min(cleanup_minutes, resolve_minutes / 3)
        resolve_minutes -= cleanup_minutes
    # YouTube lookups are what make cards; they get their share of the window first, and the year lookups
    # (MusicBrainz at one request a second) whatever is left — a card dated tomorrow beats a card not shown today
    yt_share = min(1.0, max(0.0, float(rescfg.get("youtube_share", 1.0) or 1.0)))
    yt_minutes = resolve_minutes * yt_share if resolve_minutes else None
    log.info("time: %.1f min left of the build's budget; %.1f of it for YouTube and the year lookups (YouTube's share %.1f), %.1f kept for the Cleanup reports",
             job.remaining_minutes, resolve_minutes or float("inf"), yt_minutes or float("inf"), cleanup_minutes)
    deadline = Deadline(resolve_minutes)
    yt_deadline = Deadline(yt_minutes)
    # drop things already in your year playlists (kept) or the Skipped playlist (skipped)
    saved = profile.get("saved") or {}
    saved_videos = {v.get("videoId") for v in saved.values() if isinstance(v, dict) and v.get("videoId")}
    if rcfg.get("hide_seen", True):
        before = len(items)
        items = [i for i in items if i.key not in saved]
        log.info("hid %d already-saved/skipped items", before - len(items))

    items = score_items(items, profile, cfg)
    floor = float(rcfg.get("min_score", 0))
    max_items = int(rcfg.get("max_items", 200))
    today = date.today()
    # the current timeframe first; the older releases the artist watch found are candidates only to fill a gap
    # the lane is the song's own year where the year cache already knows it (free): a source calling a 2019 song a
    # 2026 release (a re-upload, a reissue that does not say so) puts it with the older songs, not this year's
    fresh, older = split_fresh(items, cfg, today, known_years(items))
    fresh = [i for i in fresh if i.score >= floor]
    older = [i for i in older if i.score >= floor]
    # what the resolver's cache already knows, free of charge: a match that is already in a playlist is hidden here,
    # before it can take a candidate slot (the exact test by video id, applied again after resolution for new hits)
    states = cached_states(fresh + older, cfg, avoid=profile["wrong_videos"])
    if rcfg.get("hide_seen", True):
        before = len(fresh) + len(older)
        fresh = [i for i in fresh if not _known_saved(i, states, saved_videos)]
        older = [i for i in older if not _known_saved(i, states, saved_videos)]
        if before - len(fresh) - len(older):
            log.info("hid %d items whose cached YouTube match is already in a playlist", before - len(fresh) - len(older))
    # acts that had their turn lately go to the back of each half: the slots and the lookups go to songs that can
    # join the day, and the waiting ones are resolved with what is left (so they are ready when their turn comes)
    rot = Rotation.from_ratings(cfg, ratings)
    fresh, older = rot.defer(fresh), rot.defer(older)
    # the slots count only what can become a card today (a cached audio hit, or a lookup still to make); what the
    # cache says is waiting on a heal or a retry rides along outside the count, so it costs the day nothing
    slack = int(rcfg.get("candidate_slack", 60) or 0)      # live slots beyond max_items, for what resolution then folds, drops or hides
    # newcomers (acts the station has never played) get their own candidate slots, so the vetted acts, which score
    # higher, never crowd them out of resolution before the day's newcomer share is chosen (newcomers.py)
    ncfg = cfg.get("newcomers") or {}
    hist = profile.get("history")
    new_fresh = [i for i in fresh if newcomers.is_newcomer(i, hist)]
    est_fresh = [i for i in fresh if not newcomers.is_newcomer(i, hist)]
    est_fresh, est_live = select_candidates(est_fresh, max_items + slack, states)
    new_fresh, new_live = select_candidates(new_fresh, int(ncfg.get("candidates", 300) or 0), states)
    # resolution stops when its time is up, so the newcomers are taken among the vetted acts at their share of the day
    # rather than after them (in score order they came last and were the ones left unresolved)
    fresh = newcomers.lookup_order(est_fresh, new_fresh, float(ncfg.get("share", 0.3)))
    fresh_live = est_live + new_live
    # only the best older candidates are carried into resolution, so the lookup budget is spent where it can pay off
    older, older_live = select_candidates(older, int((cfg.get("backfill") or {}).get("candidates", 600) or 0), states)
    items = fresh + older
    lookups = sum(1 for i in items if states.get(i.key, (LOOKUP, None))[0] == LOOKUP)
    log.info("%d candidates in the current timeframe (%d can be cards today, %d riding along for a heal or a retry), %d older ones held in reserve (%d live); "
             "%d need a YouTube lookup (backfill window %d years)", len(fresh), fresh_live, len(fresh) - fresh_live, len(older), older_live, lookups, backfill_years(cfg))
    # the year lookups start now, beside YouTube's (other hosts, no waiting on each other): by the time the day is
    # composed most of its cards have their year in the cache, and verify_years only finishes the rest
    warm = prewarm(fresh + older, cfg, http, yt_deadline)
    resolve_all(items, cfg, yt_deadline, avoid=profile["wrong_videos"])
    # resolution renames a release to the track its video is (promote), which can give it the key of a track already in
    # the list; the score order puts the stronger one first, so the merge keeps its video and folds in the other's sources
    items.sort(key=lambda i: (-i.score, i.artist_norm))
    items = dedupe(items)
    items = collapse_shared_videos(items)   # several items on one video are one song: one card
    items = drop_by_length(items, cfg)      # an interlude or a DJ mix is not a song for the playlists (resolve.min_length / max_length)
    items = only_audio(items)               # every card plays its YouTube Music audio track; the rest wait for a later build
    if rcfg.get("hide_seen", True):
        # resolution can rename a release to its first track (new key) or land on a video that is already filed
        # under a different spelling: the video id is the exact test, so apply it now that we have one
        before = len(items)
        items = [i for i in items if i.key not in saved and not (i.youtube and i.youtube.get("videoId") in saved_videos)]
        if before - len(items):
            log.info("hid %d more items whose YouTube video is already in a playlist", before - len(items))
    items = score_items(items, profile, cfg)
    # the cards you did not get to on earlier days (carryover.py): still unrated, still not in a playlist, re-scored
    # against today's profile, so they compete with today's sightings for the places
    carried = _carried(cfg, items, profile, ratings, saved, saved_videos)
    if carried:
        items = sorted(items + carried, key=lambda i: (-i.score, i.artist_norm))
    # each act its turn: a cooling-down act's songs and anything past the day's quota per act wait, and the older
    # releases of acts that have not had a turn lately fill the places they leave
    items, held = rot.apply(items)
    items, filled = fill_from_backfill(items, cfg)
    items, held = rot.top_up(items, held)
    turns = rot.summary(held)
    if held:
        log.info("rotation: %d songs by %d acts wait their turn (%d cooling down, %d past the day's %d per act)", turns["waiting"], turns["acts"],
                 turns["cooling"], turns["over_quota"], turns["per_artist"])
    items = diversify(items, cfg)
    # the second scoring pass can move an item below the floor (a merge changed its sources, a repeat penalty)
    items = [i for i in items if i.score >= floor]
    # the day stops where the keeps do: the vetted cards the model gives too small a chance wait (quality_day), and
    # the day is as long as what is left, with the newcomers' share on top — not 400 whatever is in it
    items, quality, day_size = quality_day(items, cfg, profile, max_items)
    # the day: the best vetted cards, and the best newcomers that fit the format spread evenly among them
    items, lane = newcomers.compose(items, cfg, profile, day_size)
    if warm is not None:
        warm.join()
    verify_years(items, cfg, http, deadline)
    # the older lane was chosen by the year the source stated; now that each card has its own, a "filling in" card
    # says the year it really is, one that is this year's is not filling in, and one older than the window leaves
    items = relabel_backfill(items, cfg, today)
    # a verified year can differ from the one the source stated (a reissue, a remaster), and the year is part of what
    # the model knows: the day's cards are given their final chance and order now that every year is the song's own
    items = settle(items, profile)
    quality["expected_keeps"] = round(sum(i.keep_p or 0.0 for i in items), 1) if profile.get("model") else None
    held_over = carryover.remember(cfg, items, ratings)
    # the duplicate report is derived from the profile's raw playlist scan on every build, so a change to what
    # counts as a duplicate never waits for the next profile rebuild
    ymeta = profile.get("youtube") or {}
    dups = find_duplicates(ymeta.get("entries") or []) if ymeta.get("entries") else list(ymeta.get("duplicates") or [])
    # the reserved window, never past the job's own budget: the counterparts (YouTube Music, a few at a time) take up
    # to 60% of it first, the duplicate years (MusicBrainz, one request a second) the rest
    cleanup_window = max(0.05, min(cleanup_minutes, job.remaining_minutes)) if cleanup_minutes else None   # 0 would read as "no limit"
    cleanup = Deadline(cleanup_window)
    # tracks the playlists hold that will not stream here, with a counterpart that will (ytmusicapi, no quota)
    unavailable = unavailable_report(profile, cfg, Deadline(cleanup_window * 0.6) if cleanup_window else cleanup)
    annotate_duplicate_years(dups, cfg, http, cleanup)
    # a song counts under every problem it has (an extra copy in one year and two uploads is both)
    dup_kinds: dict[str, int] = {}
    for d in dups:
        for k in d.get("kinds") or [d.get("kind", "?")]:
            dup_kinds[k] = dup_kinds.get(k, 0) + 1
    checked_at = (profile.get("youtube") or {}).get("checked_at")
    # the full report lives in its own file (thousands of rows on a big library); feed.json only carries the counts
    write_json(SITE_DATA_DIR / "duplicates.json", {"version": 2, "checked_at": checked_at, "count": len(dups), "kinds": dup_kinds, "duplicates": dups}, compact=True)

    today_s = date.today().isoformat()
    for it in items:
        first_seen.setdefault(it.key, today_s)
        if not it.release_date:
            # the day we first saw it is a sighting, never a release date: the site must not file by it
            it.release_date, it.date_kind = date.fromisoformat(first_seen[it.key]), "sighting"
    cutoff_keys = {i.key for i in items}
    # keep first_seen bounded to the last ~60 days of items
    state["first_seen"] = {k: v for k, v in first_seen.items() if k in cutoff_keys or (date.today() - date.fromisoformat(v)).days < 60}
    write_json(STATE_PATH, state, compact=True)

    ycfg = cfg.get("youtube_music") or {}
    gcfg = cfg.get("google") or {}
    payload = {
        "generated_at": utcnow().isoformat(),
        "station": cfg["station"]["name"],
        "site_name": cfg["station"].get("site_name") or cfg["station"]["name"],
        # curator accounts are published as SHA-256 of the lower-cased address: enough for the site to recognise the
        # signed-in account, without printing anyone's email in a public file
        "google": {"client_id": gcfg.get("client_id") or "", "curator_hashes": [_email_hash(c) for c in (gcfg.get("curators") or [])],
                   "guests": bool(gcfg.get("guests", False)), "guest_playlist_title_pattern": gcfg.get("guest_playlist_title_pattern") or "{year} Picks from chrisrohn.com"},
        "youtube": {
            "playlist_title_pattern": ycfg.get("playlist_title_pattern", "{year} | Indie Discotheque"),
            "skipped_playlist_title": ycfg.get("skipped_playlist_title", "Skipped"),
            # config ids are authoritative; anything the profile discovered by title only fills gaps
            "playlists": {**((profile.get("youtube") or {}).get("years") or {}), **{str(y): p for y, p in (ycfg.get("playlists") or {}).items()}},
            "skipped_playlist_id": (profile.get("youtube") or {}).get("skipped") or ycfg.get("skipped_playlist_id") or "",
            "skips_in_youtube": bool(ycfg.get("skips_in_youtube", False)),
            "daily_quota": max(0, int(ycfg.get("daily_quota") or DAILY_QUOTA)),   # the project's YouTube API units a day: the site paces itself against it
            "channel_id": (profile.get("youtube") or {}).get("channel") or ycfg.get("channel_id") or "",
            "region": str(ycfg.get("region") or "US"),   # where availability is judged: the build's scan, the site's audit and its replacement search agree on it
            # songs that appear more than once across the year playlists: counts here, the full list in data/duplicates.json
            "duplicates_count": len(dups),
            "duplicates_kinds": dup_kinds,
            "duplicates_checked_at": checked_at,
            # greyed-out playlist rows and how many have a streamable counterpart; the rows are in data/unavailable.json
            "unavailable_count": unavailable["count"],
            "unavailable_with_alt": unavailable["with_counterpart"],
            "unavailable_pending": unavailable["pending"],
            # playlist rows that are the video rather than the audio track, and how many have the audio side to swap in
            "video_count": unavailable.get("video", 0),
            "video_with_audio": unavailable.get("video_with_audio", 0),
            "video_pending": unavailable.get("video_pending", 0),
            # what today's cards play: the audio track, the video (no audio side paired yet), or an upload of unknown kind
            "audio": audio_summary(items),
            # the music-video playlist the Video tab files approved videos into, and how many cards know their video side
            "videos_playlist_id": str(ycfg.get("videos_playlist_id") or ""),
            "videos": video_summary(items),
        },
        "picks": profile.get("picks") or [],
        "learned": public_summary(profile["learned"]),
        "feed_health": _feed_health(profile),
        "lastfm_user": cfg["station"]["lastfm_user"],
        "repo": cfg["station"].get("repo") or "",
        # `lastfm` says whether Last.fm answered the profile build; when it refused, the site says so on the Feed
        "profile": {"built_at": profile.get("built_at"), "counts": profile.get("counts"), "lastfm": profile.get("lastfm")},
        "years": _year_range(cfg),
        "count": len(items),
        "new_today": sum(1 for i in items if first_seen.get(i.key) == today_s),
        # the current timeframe and what filled it: the site's "new releases only" filter hides years before recent_since
        "recent_since": today.year - (backfill_years(cfg) or 1),
        "fresh_playable": filled["fresh_playable"],
        "backfill": sum(1 for i in items if i.backfill),
        "backfill_candidates": filled["older"],
        # songs held back so other acts get a turn: by acts you rated lately (cooling) or past the day's quota per act
        "rotation": turns,
        # cards from earlier days you did not get to, back in today's list (carryover.py), and how many are remembered
        "carried": sum(1 for i in items if i.carried),
        # acts new to the station in today's list, and how many newcomers fit the format or did not (newcomers.py)
        "newcomers": lane,
        "carryover_held": held_over,
        # the keep model's report (held-out AUC against the old score's, calibration, the strongest features), or
        # null on a day it did not rank; and what the day's bar did: how likely a card had to be, how many waited
        "model": public_model(profile.get("model")),
        "quality": quality,
        "sources": sorted({s.split(":")[0] for i in items for s in i.sources}),
        # the named feeds the site can switch off one by one: blogs by name (as before), stations and channels by
        # their full source label
        "blogs": sorted({s.split(":", 1)[1] for i in items for s in i.sources if s.startswith("rss:")})
        + sorted({s for i in items for s in i.sources if ":" in s and s.split(":")[0] in NAMED_FAMILIES and not s.startswith("rss:")}),
        "items": [_public_item(i, first_seen.get(i.key)) for i in items],
    }
    write_json(FEED_PATH, payload, compact=True)
    _write_history(today_s, items)
    _write_rss(cfg, payload)
    http.save()
    log.info("feed: %d items (%d new today)", payload["count"], payload["new_today"])
    return payload


QUALITY_DEFAULTS = {"enabled": True, "floor": 0.6, "min_cards": 150, "long_shots": 0.05}


def quality_day(items: list[Item], cfg: dict, profile: dict, max_items: int, today: date | None = None) -> tuple[list[Item], dict, int]:
    """The day, cut where the keeps stop. Returns (the cards, what the bar did, how long the day is).

    With a keep model (model.py), a card by an act the station plays joins the day when its chance of being kept is
    at least `quality.floor` × your keep rate of the last two weeks (0.6 × 22% ≈ 13% on 2026-12-04). On the held-out
    cards of 11-18 → 12-04 the fifth the model liked least was kept 6% of the time: a hundred cards a day for six
    keeps. Those wait — nothing is lost, the sources bring them back every day and their chance is worked out afresh
    (an act you start keeping lifts its other songs over the bar). Three things keep the bar honest:
      * a thin day is still a day: with fewer than `min_cards` over the bar, the best under it come back, marked;
      * a few of the cards under the bar are shown anyway (`long_shots`, a share of the day, drawn by the date so
        a rebuild draws the same ones): a model that only ever sees what it liked can never learn it was wrong;
      * the newcomers are not judged by it at all: they hold their share of the day in their own lane.
    Without a model nothing is cut and the day is `max_items`, exactly as before."""
    q = {**QUALITY_DEFAULTS, **((cfg.get("quality") or {}) if isinstance(cfg.get("quality"), dict) else {})}
    model = profile.get("model")
    if not model or not q.get("enabled", True):
        return items, {"enabled": False}, max_items
    today = today or date.today()
    hist = profile.get("history")
    new = [i for i in items if newcomers.is_newcomer(i, hist)]
    est = sorted((i for i in items if not newcomers.is_newcomer(i, hist)), key=lambda i: (-(i.keep_p or 0.0), i.artist_norm))
    bar = round(float(q["floor"]) * model.base, 4)
    above = [i for i in est if (i.keep_p or 0.0) >= bar]
    below = [i for i in est if (i.keep_p or 0.0) < bar]
    thin = below[: max(0, int(q["min_cards"]) - len(above))]
    rest = below[len(thin):]
    for it in thin:
        it.reasons.append("under the usual bar: a thin day")
    n_long = min(len(rest), round(float(q["long_shots"]) * (len(above) + len(thin))))
    long_shots = sorted(rest, key=lambda i: hashlib.sha1(f"{today.isoformat()}|{i.key}".encode()).hexdigest())[:n_long]
    for it in long_shots:
        it.long_shot = True
        it.reasons.append("a long shot: shown to keep the ranking honest")
    vetted = (above + thin + long_shots)[:max_items]
    ncfg = cfg.get("newcomers") or {}
    share = min(0.9, max(0.0, float(ncfg.get("share", 0.3)))) if ncfg.get("enabled", True) and new else 0.0
    size = min(max_items, max(len(vetted), round(len(vetted) / (1.0 - share))))
    held = len(rest) - len(long_shots)
    stats = {"enabled": True, "bar": bar, "keep_rate": model.base, "over_bar": len(above), "thin_day": len(thin), "long_shots": len(long_shots), "held": held}
    log.info("quality: %d vetted cards are at least %.0f%% likely to be kept (%.1f × your recent %.0f%%); %d under the bar wait, %d of them shown as long shots%s; the day is %d cards",
             len(above), bar * 100, float(q["floor"]), model.base * 100, held + len(long_shots), len(long_shots),
             f", {len(thin)} more back for a thin day" if thin else "", size)
    return sorted(vetted + new, key=lambda i: (-i.score, i.artist_norm)), stats, size


def settle(items: list[Item], profile: dict, today: date | None = None) -> list[Item]:
    """The day's final order, once every year is verified: each vetted card's chance worked out again (the year is
    part of it) and the list sorted by it, the newcomers spread through it as before. Without a model: as it was."""
    model = profile.get("model")
    if not model:
        return items
    today = today or date.today()
    est = [i for i in items if not i.newcomer]
    new = [i for i in items if i.newcomer]
    for it in items:
        it.keep_p = model.p(it, today)
    for it in est:
        it.score = round(10.0 * it.keep_p, 3)
    est.sort(key=lambda i: (-i.score, i.artist_norm))
    return newcomers.interleave(est, new)


def public_model(model) -> dict | None:
    """What feed.json says about the keep model: how many outcomes it was fitted on, how it did on the newest ones
    it had not seen (against the old score), its calibration and its strongest features."""
    if not model:
        return None
    r = model.report
    return {k: r.get(k) for k in ("outcomes", "kept", "since", "holdout", "holdout_from", "auc", "auc_score", "top_half_keeps", "top_half_keeps_score",
                                  "calibration", "base", "features", "strongest")}


def _carried(cfg: dict, items: list[Item], profile: dict, ratings: dict, saved: dict, saved_videos: set[str]) -> list[Item]:
    """Earlier days' unrated cards that may join today: playable, not already in today's list (by key or by video),
    re-scored, each saying since when it has been waiting."""
    have = {i.key for i in items} | {v for i in items if (v := (i.youtube or {}).get("videoId"))}
    back = [c for c in carryover.waiting(cfg, ratings, saved, saved_videos)
            if c.key not in have and (c.youtube or {}).get("videoId") not in have and is_audio(c.youtube)]
    if not back:
        return []
    back = score_items(back, profile, cfg)
    for c in back:
        try:
            when = date.fromisoformat(str(c.carried))
            c.reasons.append(f"still waiting from {when:%b} {when.day}")
        except ValueError:
            c.reasons.append("still waiting from an earlier day")
    return back


def _known_saved(it: Item, states: dict[str, tuple[str, str | None]], saved_videos: set[str]) -> bool:
    """The cache already pairs this item with a video that sits in a year playlist or the Skipped playlist."""
    vid = states.get(it.key, (LOOKUP, None))[1]
    return bool(vid) and vid in saved_videos


def select_candidates(items: list[Item], cap: int, states: dict[str, tuple[str, str | None]]) -> tuple[list[Item], int]:
    """The candidates carried into resolution, in score order: the live ones (a cached audio hit, or an item that
    needs a lookup) up to `cap`, plus every item the cache already knows is not a card today (a video with no
    audio side, a miss not yet due), which rides along uncounted for its heal or its retry. Returns (the list, how
    many are live). Without a cache preview every item counts as live, exactly as before."""
    out: list[Item] = []
    live = 0
    for it in items:
        state = states.get(it.key, (LOOKUP, None))[0]
        if state in (AUDIO, LOOKUP):
            if live >= cap:
                continue
            live += 1
        out.append(it)
    return out, live


def only_audio(items: list[Item]) -> list[Item]:
    """The items that have their YouTube Music audio track. A song with no match, a video-only match or an upload of
    unknown kind is not a card today: the resolver's cache brings it back for another try on a later build."""
    kept = [i for i in items if is_audio(i.youtube)]
    if len(kept) < len(items):
        none = sum(1 for i in items if not (i.youtube or {}).get("videoId"))
        unknown = sum(1 for i in items if (i.youtube or {}).get("videoId") and not (i.youtube or {}).get("videoType"))
        log.info("audio: %d items left for another build (%d with no YouTube Music match, %d matched to a video with no audio track, %d to an upload of unknown kind); %d cards play",
                 len(items) - len(kept), none, len(items) - len(kept) - none - unknown, unknown, len(kept))
    return kept


def _email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


YEAR_FIELDS = ("year", "year_source", "year_confidence", "year_evidence", "year_check", "original_year", "reissue_year")


def recheck_years(cfg: dict, budget_minutes: float | None = None, http=None) -> dict:
    """Between builds (the Discover workflow's hourly runs, `python -m discovery years`): the published cards whose
    year no catalogue has been asked about yet (year_check "pending": the build ran out of time) are looked up now,
    and feed.json is rewritten with what was found — so a card is checked within the hour, not tomorrow. The full
    item comes from the carry-over store (data/carryover.json keeps every card shown, with the fields feed.json
    leaves out); nothing else in the feed changes. Returns the counts, `changed` saying whether feed.json was
    rewritten."""
    feed = read_json(FEED_PATH, None)
    rows = (feed or {}).get("items") or []
    todo = [r for r in rows if r.get("year_check") == "pending"]
    out = {"pending": len(todo), "looked": 0, "settled": 0, "changed": False}
    if not todo:
        log.info("years: every card in the published feed has been checked; nothing to do")
        return out
    store = carryover.load()
    items: list[Item] = []
    for r in todo:
        row = (store.get(r.get("id")) or {}).get("item")
        if not row:
            continue
        try:
            it = carryover.item_from(row)
        except TypeError:
            continue
        if it.key != r.get("id"):
            continue
        it.score = float(r.get("score") or 0)
        it.backfill = bool(r.get("backfill"))
        it.reasons = list(r.get("reasons") or [])
        items.append(it)
    counts = verify_years(items, cfg, http or Http("sources", ttl_hours=20), Deadline(budget_minutes))
    out["looked"] = counts["looked"]
    by_id = {it.key: it for it in items}
    today = date.today()
    since = today.year - (backfill_years(cfg) or 0)
    for r in rows:
        it = by_id.get(r.get("id"))
        if it is None or it.year_check == "pending":
            continue
        out["settled"] += 1
        for k in YEAR_FIELDS:
            r[k] = getattr(it, k)
        if (link := safe_url(it.links.get("Data provided by Discogs"))):
            r.setdefault("links", {})["Data provided by Discogs"] = link
        if r.get("backfill") and it.year and not it.year_check:
            # the same relabel as the build's (relabel_backfill), short of taking a published card away
            if it.year >= today.year:
                r["backfill"] = False
                r["reasons"] = [x for x in r.get("reasons") or [] if not x.startswith(_FILLING)]
            elif it.year >= since:
                r["reasons"] = [f"{_FILLING} {it.year}" if x.startswith(_FILLING) else x for x in r.get("reasons") or []]
    if out["settled"]:
        feed["years_checked_at"] = utcnow().isoformat()
        write_json(FEED_PATH, feed, compact=True)
        out["changed"] = True
    log.info("years: %d published cards were waiting on a year check; %d looked up, %d settled, %d still waiting",
             out["pending"], out["looked"], out["settled"], out["pending"] - out["settled"])
    return out


def release_year(it: Item) -> int | None:
    """The year a source stated for an item: its release (or sighting) date, else the year it named."""
    if it.release_date:
        return it.release_date.year
    return it.stated_year or it.year


def is_fresh(it: Item, cfg: dict, today: date | None = None, known: int | None = None) -> bool:
    """The current timeframe: dated (released or sighted) within `ranking.fresh_days`, or from this calendar year at
    all — a feed of new music counts everything released this year as current, whatever month it landed in. An item
    with no date and no year is current too: a blog post gets its sighting date later.

    `known` is the song's own year when the year cache has verified it: a release the source dates now but the
    catalogues know from an earlier year (a re-upload, a reissue that does not say so) is not current — only last
    year's song released inside the window still is. A sighting (radio, a blog, a channel) is what is being heard
    now and stays current whatever its year; it is filed under that year all the same."""
    today = today or date.today()
    days = int((cfg.get("ranking") or {}).get("fresh_days", 90) or 90)
    claims_release = bool(it.stated_year) or (it.release_date is not None and it.date_kind == "release")
    if known is not None and claims_release and known < today.year:
        return known == today.year - 1 and it.release_date is not None and (today - it.release_date).days <= days
    if it.release_date and (today - it.release_date).days <= days:
        return True
    y = release_year(it)
    return y is None or y >= today.year


def split_fresh(items: list[Item], cfg: dict, today: date | None = None, known: dict[str, int] | None = None) -> tuple[list[Item], list[Item]]:
    """Partition scored items into the current timeframe and the backfill window (older, back to `backfill.years`,
    flagged `backfill`); anything older than the window is dropped. `known` holds the years the year cache has
    verified (years.known_years), which win over what a source stated. With backfill off everything is current, as
    before. Both halves keep their order."""
    today = today or date.today()
    known = known or {}
    years = backfill_years(cfg)
    if not years:
        return list(items), []
    fresh: list[Item] = []
    older: list[Item] = []
    since = today.year - years
    for it in items:
        k = known.get(it.key)
        if is_fresh(it, cfg, today, k):
            fresh.append(it)
        elif (k or release_year(it) or 0) >= since:
            it.backfill = True
            older.append(it)
    return fresh, older


_FILLING = "filling in from"


def relabel_backfill(items: list[Item], cfg: dict, today: date | None = None) -> list[Item]:
    """After verify_years: the "filling in" cards were chosen by the year their source stated. A card whose checked
    year (no year check outstanding) is this year's is current music, not filling in; one older than the backfill
    window was never what the window is for (a 1981 song on a 2024 reissue) and leaves the day; the rest say the year
    they really are."""
    today = today or date.today()
    years = backfill_years(cfg)
    if not years:
        return items
    since = today.year - years
    out: list[Item] = []
    dropped = 0
    for it in items:
        if it.backfill and it.year and not it.year_check:
            if it.year >= today.year:
                it.backfill = False
                it.reasons = [r for r in it.reasons if not r.startswith(_FILLING)]
            elif it.year < since:
                dropped += 1
                continue
            else:
                it.reasons = [f"{_FILLING} {it.year}" if r.startswith(_FILLING) else r for r in it.reasons]
        out.append(it)
    if dropped:
        log.info("backfill: %d older cards left the day, their own year before %d (the source dated a later edition)", dropped, since)
    return out


def fill_from_backfill(items: list[Item], cfg: dict) -> tuple[list[Item], dict]:
    """After resolution: keep every current item, then the best playable older ones — at least `backfill.min` of
    them whenever that many exist (the last few years of your artists' catalogues are part of every day, not only
    a thin one: on 2026-09-18 those older cards were kept at 35–40% against 19% for this year's), and more up to
    `backfill.max` when fewer than `backfill.target` current cards can be played — each with a "filling in from
    <year>" reason. Returns the list (fresh first, then the fill, in score order) and the counts for the log and
    the payload. Playable means the audio track (every card in the day is, by the time this runs)."""
    bcfg = cfg.get("backfill") or {}
    fresh = [i for i in items if not i.backfill]
    older = [i for i in items if i.backfill and is_audio(i.youtube)]
    supply = sum(1 for i in fresh if is_audio(i.youtube))
    target = int(bcfg.get("target", 0) or 0)
    cap = int(bcfg.get("max", 0) or 0)
    floor = int(bcfg.get("min", 0) or 0)
    take = older[: max(0, min(cap, max(floor, target - supply)))] if backfill_years(cfg) else []
    for it in take:
        y = release_year(it)
        it.reasons.append(f"{_FILLING} {y}" if y else f"{_FILLING} an earlier year")

    if older or take:
        log.info("backfill: %d playable current cards (target %d); %d of %d older playable candidates fill the gap", supply, target, len(take), len(older))
    return fresh + take, {"fresh_playable": supply, "older": len(older), "used": len(take)}


NAMED_FAMILIES = ("rss", "radio", "youtube", "reddit", "bandcamp", "apple")   # source families whose members have names of their own
_PRIVATE_FIELDS = ("artist_mbids", "listen_count", "featuring", "remixer", "remix_kind", "blurb", "stated_year", "station_plays", "similar_to", "fit")
_PRIVATE_YT_FIELDS = ("title", "artists", "via", "albumBrowseId", "trackCount", "duration", "videoFrom", "albumType")


def _public_item(it: Item, first_seen: str | None) -> dict:
    """What feed.json carries per item: everything the site reads, nothing it doesn't (about a third of the bytes).
    `youtube.video` is the official video paired with the card's audio track (the Video tab lists it once the song
    is kept); a card asked and found without one carries no key at all."""
    d = it.to_dict()
    for k in _PRIVATE_FIELDS:
        d.pop(k, None)
    # the chance the card is kept, as `p` (absent on a day no model ranked); a long shot says so only when it is one
    p = d.pop("keep_p", None)
    if p is not None:
        d["p"] = round(p, 3)
    if d.pop("long_shot", False):
        d["long_shot"] = True
    if d.get("youtube"):
        d["youtube"] = {k: v for k, v in d["youtube"].items() if k not in _PRIVATE_YT_FIELDS and not (k in ("video", "videoKind") and not d["youtube"].get("video"))}
    d["links"] = {k: s for k, u in (d.get("links") or {}).items() if (s := safe_url(u))}
    d["first_seen"] = first_seen
    return d


def _write_history(today_s: str, items: list[Item], keep_days: int = 90) -> None:
    """One file per build: the ids, plus the per-item facts learn.py needs later (source, tags, artist, video), and
    the rank and score each had, so a pass is only counted for what was on screen and the score can be calibrated."""
    hist = SITE_DATA_DIR / "history"
    rows = [{"id": i.key, "v": (i.youtube or {}).get("videoId"), "a": i.artist, "s": i.sources, "t": i.tags, "r": n + 1, "sc": round(i.score, 2), "y": i.year, "m": i.match_kind, "af": i.affinity,
             "hp": i.station_plays, **({"c": i.carried} if i.carried else {}), **({"n": 1} if i.newcomer else {}),
             **({"p": round(i.keep_p, 3)} if i.keep_p is not None else {}), **({"ls": 1} if i.long_shot else {})}
            for n, i in enumerate(items)]
    write_json(hist / f"{today_s}.json", {"date": today_s, "ids": [i.key for i in items], "items": rows}, compact=True)
    cutoff = (date.today() - timedelta(days=keep_days)).isoformat()
    for f in hist.glob("*.json"):
        if f.stem < cutoff:
            f.unlink()


def _clean_tags(items: list[Item], profile: dict) -> None:
    """Blog/radio/channel feeds ship article categories ("news", "video", artist names) as tags. Keep only genre words:
    tags the profile knows, or ones that look like genres. Catalogue sources (MusicBrainz, Bandcamp) already send genres."""
    known = set(profile.get("tags") or {})
    genre_words = ("pop", "disco", "house", "electro", "synth", "wave", "punk", "rock", "soul", "funk", "indie", "dance", "techno",
                   "ambient", "folk", "jazz", "psych", "shoegaze", "dream", "lo-fi", "lofi", "r&b", "rnb", "hip hop", "garage", "balearic",
                   "boogie", "italo", "krautrock", "downtempo", "trip hop", "breakbeat", "bass", "club", "alternative", "electronic")
    for it in items:
        if not it.tags:
            continue
        cleaned = []
        for t in it.tags:
            tn = t.lower().strip()
            genre = tn in known or any(w in tn for w in genre_words)
            # a tag that is the artist's own name (or one of its words) is a category, not a genre: "pop" on Popcaan stays
            artist_l = (it.artist or "").lower()
            if genre and tn not in cleaned and tn != artist_l and tn not in artist_l.split():
                cleaned.append(tn)
        it.tags = cleaned[:6]


def _feed_health(profile: dict | None = None) -> dict:
    """Every source's row for ⚙ → feed health, and one for Last.fm itself when the profile build was refused: the
    profile is rebuilt every few days, so its trouble is carried here until a rebuild goes through."""
    from .sources import HEALTH
    out = dict(HEALTH)
    lf = (profile or {}).get("lastfm") or {}
    if lf.get("ok") is False:
        out["last.fm (profile)"] = {"ok": False, "entries": int(lf.get("calls") or 0), "kept": 0,
                                    "error": f"{lf.get('error') or 'refused'} since {lf.get('since') or '?'}; profile carried from {str(lf.get('snapshot') or 'nothing')[:10]}"[:120]}
    return out


def _year_range(cfg: dict) -> list[int]:
    ycfg = cfg.get("youtube_music") or {}
    lo = int(ycfg.get("first_year", 1979))
    # a pinned year ahead of the calendar (next year's playlist made in December) is offered as soon as it exists
    pinned = [int(y) for y in (ycfg.get("playlists") or {}) if str(y).isdigit()]
    hi = max([date.today().year, int(ycfg.get("last_year", date.today().year)), *pinned])
    return list(range(hi, lo - 1, -1))


def _write_rss(cfg: dict, payload: dict) -> None:
    domain = cfg["station"].get("domain", "chrisrohn.com")
    esc = html.escape
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/"><channel>',
        f"<title>{esc(cfg['station'].get('site_name') or payload['station'])}</title>",
        f"<link>https://{domain}/</link>",
        f"<description>Daily new-music discovery feed: candidates for the {esc(payload['station'])} playlists on YouTube Music</description>",
        f'<atom:link href="https://{domain}/feed.xml" rel="self" type="application/rss+xml"/>',
        f"<lastBuildDate>{_rfc822(payload['generated_at'])}</lastBuildDate>",
        "<language>en</language>",
        "<ttl>720</ttl>",
        "<docs>https://www.rssboard.org/rss-specification</docs>",
    ]
    # a reader wants newest first: the day a track entered the feed, then the score
    ordered = sorted(payload["items"], key=lambda i: (str(i.get("first_seen") or ""), float(i.get("score") or 0)), reverse=True)
    for it in ordered[:100]:
        yt = it.get("youtube") or {}
        link = f"https://music.youtube.com/watch?v={yt['videoId']}" if yt.get("videoId") else next(iter(it.get("links", {}).values()), f"https://{domain}/")
        # a reader sees what the card says (release, why it is here), never the internal score
        bits = [" ".join(b for b in (it.get("release_type"), it.get("release")) if b), ", ".join(it.get("reasons", [])), f"card: https://{domain}/?t={it['id']}"]
        desc = " · ".join(b for b in bits if b)
        seen = _rfc822(it.get("first_seen") or it.get("release_date") or "")
        art = it.get("artwork") or yt.get("thumbnail")
        parts.append(
            "<item>"
            f"<title>{esc(it.get('display') or (it['artist'] + ' - ' + it['title']))}</title>"
            f"<link>{esc(link)}</link>"
            f"<guid isPermaLink=\"false\">{it['id']}</guid>"
            + (f"<pubDate>{seen}</pubDate>" if seen else "")
            + "".join(f"<category>{esc(t)}</category>" for t in (it.get("tags") or [])[:6])
            + (f'<media:thumbnail url="{esc(art)}"/>' if safe_url(art) else "")
            + f"<description>{esc(desc)}</description>"
            "</item>"
        )
    parts.append("</channel></rss>")
    (SITE_DATA_DIR.parent / "feed.xml").write_text("\n".join(parts), encoding="utf-8")


def _rfc822(iso: str) -> str:
    """RSS wants RFC 822 dates; ours are ISO (a date, or a timestamp with offset). Anything else → "" (no element)."""
    from datetime import datetime
    from email.utils import format_datetime
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso) if "T" in iso else datetime.fromisoformat(iso + "T06:00:00+00:00")
    except ValueError:
        return ""
    return format_datetime(dt)
