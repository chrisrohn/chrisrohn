"""python -m discovery <command>

  profile           rebuild the taste profile (Last.fm + your playlists + similar artists)
  build             fetch sources, score, resolve, write site/data/feed.json (+ feed.xml, history)
  daily             profile (if stale or from an older pipeline version) + build + catalog, inside `job.budget_minutes`
  catalog           the infill catalog for earlier years: Last.fm history → site/data/catalog.json
  concerts          upcoming shows near Detroit by the artists played in the last year → site/data/concerts.json
  videos            the video side of every song the year playlists hold, for the Video tab → site/data/videos.json
  cleanup           the nightly clean-up of the year playlists (one copy of each take, playable, in its verified year)
                    → site/data/cleanup.json; writes only with YT_CLIENT_ID/YT_CLIENT_SECRET/YT_REFRESH_TOKEN set
  spins             log what the followed SomaFM and DI.FM channels aired this hour → data/cache/spins.json (spins.py)
  years             between builds: look up the year of every published card not checked yet, rewrite feed.json
                    (`resolve.recheck_minutes`; the Catalog workflow runs it first)
  seed-everynoise   scrape frozen Everynoise genre pages into data/seeds_everynoise.json
"""
from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime, timedelta

from .util import DATA_DIR, PROFILE_VERSION, Http, ensure_dirs, load_config, log, read_json, setup_logging


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m discovery", description="Chris Rohn's New Music: the daily discovery pipeline.",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = p.add_subparsers(dest="command")
    sub.add_parser("profile", help="rebuild the taste profile")
    sub.add_parser("build", help="fetch sources, score, resolve and write the feed")
    daily = sub.add_parser("daily", help="profile (when stale) + build; the default")
    daily.add_argument("--rebuild-profile", action="store_true", help="rebuild the profile even if it is fresh")
    sub.add_parser("catalog", help="build the infill catalog (site/data/catalog.json) from Last.fm history")
    sub.add_parser("concerts", help="build the concert list (site/data/concerts.json): shows near Detroit by the artists played in the last year")
    sub.add_parser("videos", help="build the Video tab's list (site/data/videos.json): the official videos of the songs the year playlists hold")
    clean = sub.add_parser("cleanup", help="the nightly clean-up of the year playlists (site/data/cleanup.json)")
    clean.add_argument("--plan", action="store_true", help="plan only: write nothing to YouTube, publish what a night would do")
    clean.add_argument("--force", action="store_true", help="run even if tonight's run already happened (Pacific quota day)")
    clean.add_argument("--automatic", action="store_true", help="a scheduled run: it only plans until the clean-up has been run once by hand")
    clean.add_argument("--auth", action="store_true", help="one-time sign-in: print the refresh token for the YT_REFRESH_TOKEN secret")
    clean.add_argument("--store", action="store_true", help="with --auth, inside GitHub Actions: save the sign-in as the YTMUSIC_OAUTH_JSON secret (ADMIN_PAT) instead of printing it")
    sub.add_parser("spins", help="log what the followed radio channels aired this hour (data/cache/spins.json)")
    sub.add_parser("years", help="check the year of every published card the build had no time for (rewrites site/data/feed.json)")
    sub.add_parser("seed-everynoise", help="scrape frozen Everynoise genre pages into data/seeds_everynoise.json")
    return p


def _profile_stale(cfg: dict) -> bool:
    prof = read_json(DATA_DIR / "profile.json", None)
    if not (prof and prof.get("built_at") and prof.get("version") == PROFILE_VERSION):   # older shapes get rebuilt
        return True
    built = datetime.fromisoformat(prof["built_at"])
    return datetime.now(UTC) - built > timedelta(days=int(cfg["profile"].get("rebuild_days", 3)))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    setup_logging()
    ensure_dirs()
    cfg = load_config()
    cmd = args.command or "daily"

    if cmd == "profile":
        from .profile import build_profile

        build_profile(cfg, Http("profile", ttl_hours=72))
        return 0
    if cmd == "build":
        from .build import build_feed

        build_feed(cfg)
        return 0
    if cmd == "catalog":
        from .build import recheck_years
        from .catalog import build_catalog

        # the published feed's cards the build had no time to date come first: they are today's, the catalog's are not
        t0 = time.monotonic()
        recheck_years(cfg, float((cfg.get("resolve") or {}).get("recheck_minutes", 8) or 0) or None)
        total = float((cfg.get("catalog") or {}).get("time_budget_minutes", 35) or 35)
        build_catalog(cfg, deadline_minutes=max(1.0, total - (time.monotonic() - t0) / 60))
        return 0
    if cmd == "concerts":
        from .concerts import build_concerts

        build_concerts(cfg)
        return 0
    if cmd == "videos":
        from .videos import build_videos

        build_videos(cfg)
        return 0
    if cmd == "cleanup":
        import os

        from .cleanup import authorize, run

        if args.auth:
            env = lambda *ks: next((os.environ[k].strip() for k in ks if os.environ.get(k, "").strip()), "")   # noqa: E731
            cid = env("YT_CLIENT_ID", "YTMUSIC_OAUTH_CLIENT_ID") or (input("OAuth client id: ").strip() if not args.store else "")
            secret = env("YT_CLIENT_SECRET", "YTMUSIC_OAUTH_CLIENT_SECRET") or (input("OAuth client secret: ").strip() if not args.store else "")
            if not cid or not secret:
                raise SystemExit("No OAuth client: set YTMUSIC_OAUTH_CLIENT_ID and YTMUSIC_OAUTH_CLIENT_SECRET (SETUP.md §4).")
            authorize(cid, secret, store=args.store, cfg=cfg)
            return 0
        run(cfg, force=args.force, plan_only=args.plan, manual=not args.automatic)
        return 0
    if cmd == "daily":
        from .build import build_feed
        from .catalog import build_catalog
        from .concerts import build_concerts
        from .profile import build_profile
        from .videos import build_videos

        t0 = time.monotonic()
        if getattr(args, "rebuild_profile", False) or _profile_stale(cfg):
            build_profile(cfg, Http("profile", ttl_hours=72))
        else:
            log.info("profile is fresh (built %s)", read_json(DATA_DIR / "profile.json", {}).get("built_at"))
        # the workflow kills the job at its timeout, losing the day's data; the build stops itself before that and
        # leaves the rest to the rotating cursors, so a slow day still publishes a feed
        budget = float((cfg.get("job") or {}).get("budget_minutes") or 0) or None
        left = max(2.0, budget - (time.monotonic() - t0) / 60) if budget else None
        if budget:
            log.info("job budget: %.0f min, %.1f spent on the profile, %.1f left for the feed", budget, (time.monotonic() - t0) / 60, left)
        build_feed(cfg, budget_minutes=left)
        if (cfg.get("catalog") or {}).get("in_daily", False):
            # the catalog takes what is left of the job: the feed comes first, the job dies at its timeout
            left = float((cfg.get("catalog") or {}).get("job_budget_minutes", 40)) - (time.monotonic() - t0) / 60
            build_catalog(cfg, deadline_minutes=max(0.0, left))
        if (cfg.get("concerts") or {}).get("in_daily", False):
            left = float((cfg.get("catalog") or {}).get("job_budget_minutes", 40)) - (time.monotonic() - t0) / 60
            build_concerts(cfg, deadline_minutes=max(0.0, left))
        if (cfg.get("videos") or {}).get("in_daily", False):
            # the Video tab's list is rewritten from the cache (decisions made on the tab leave it, songs kept since
            # join it); lookups only with what is left of the job, the Videos workflow does the bulk of them
            left = float((cfg.get("videos") or {}).get("job_budget_minutes", 41)) - (time.monotonic() - t0) / 60
            build_videos(cfg, deadline_minutes=max(0.0, left))
        return 0
    if cmd == "years":
        from .build import recheck_years

        recheck_years(cfg, float((cfg.get("resolve") or {}).get("recheck_minutes", 8) or 0) or None)
        return 0
    if cmd == "spins":
        from .spins import collect

        collect(cfg)
        return 0
    if cmd == "seed-everynoise":
        from .profile import scrape_everynoise

        scrape_everynoise(cfg, Http("everynoise", ttl_hours=24 * 30))
        return 0
    _parser().print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
