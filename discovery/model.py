"""The keep model: how likely each card is to be kept, learned from every card you have rated.

The score in score.py is a sum of weights somebody chose (an affinity is worth 4, a tag 1.2, freshness 1) with the
keep rates of learn.py added on top. It ranks a day little better than chance at the bottom: measured on the cards
rated 2026-11-15 → 12-04 (4,500 of them, none of which the model had seen) it orders a kept card above a skipped one
65% of the time, and the 250 cards under a day's first 150 were kept 10–15% of the time whatever their order. That
tail is the slog. This module replaces the chosen weights with fitted ones: a logistic regression over what is known
about a card when it is ranked, trained on the outcome of every rated card the history files still hold (17,158 on
2026-12-04). Fitted on the older four fifths of them and tried on the newest fifth (3,432 cards from 11-18 on) it
orders a kept card above a skipped one 73% of the time, its better half holds 74% of the keeps (the score's: 67%),
its least likely fifth was kept 6% of the time and its most likely 46% — and, the point, it says how likely each
card is, so a day can stop where the keeps do (build.quality_day) instead of always running to 400.

What it knows about a card, all of it as things stood the moment the card was rated (nothing from later leaks in):
  * your record with the act — songs of theirs you kept and skipped, the smoothed rate against your overall one,
    whether the last verdict was a keep (kept 44% of the time) or a skip (24%, and 9% after nine skips in a row);
  * your record with the release — whether you kept another song of it, how many you skipped (−1.2 in log-odds);
  * the act's place on the station — songs in the year playlists, all-time plays, tracks played, plays a track, each
    counted only from songs first played before that moment (the scrobble walk dates them), and whether the station
    has played this very song;
  * how the profile knows the act (you play them, in your playlists, similar, genre, unknown) and its affinity;
  * the release — this year's (kept 17%) or an earlier year's (30%), how many years back, undated;
  * every source that sighted it, by name (DI.FM electropop 72%, SomaFM poptron 64%, Deezer 36%, ListenBrainz 12%),
    and how many did; whether the title says live, demo, instrumental, remix or remaster;
  * how the feed has been going lately (your keep rate over the last few hundred cards): an act's best songs go
    first, so the same kind of card keeps less well once you have rated through its catalogue.

What it does not use, because on held-out cards it added nothing: the genre tags (the acts and the sources already
say it), how long a card has been carried over, the song's length, album type or whether it has a video. What would
help and is not known here is how the song sounds.

The fit is plain: Adagrad over sparse rows, L2, a fixed shuffle so a rebuild of the same data gives the same model,
recent outcomes weighing more (`half_life_days`) so the probabilities follow this month's keep rate rather than
September's. No dependency beyond the standard library; training takes a few seconds. Every build first fits on the
older four fifths of the outcomes and scores the newest fifth — that held-out AUC, the old score's on the same
cards, and the calibration are logged and published (feed.json → model, ⚙ → Stats) — then fits on everything. If
the held-out AUC is not better than the old score's, or there are too few outcomes, the model stands down and the
build ranks by the score as before: it has to earn its place every day.

The acts new to the station keep their own lane (newcomers.py) and their own ranking: the model has seen few of
them, and what vouches for a newcomer (the fit of sources/lastfm_similar.py) is not in the history files yet.
"""
from __future__ import annotations

import bisect
import math
import random
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from . import util
from .rotation import acts
from .util import log, norm, read_json, split_artists

DEFAULTS = {
    "enabled": True,
    "min_outcomes": 1500,        # rated cards (with their history row) below which there is no model
    "min_keeps": 150,
    "min_count": 25,             # a source or a tag needs this many rated cards to get a weight of its own
    "half_life_days": 45.0,      # an outcome this old counts half in the fit
    "epochs": 14,
    "l2": 2e-4,
    "learning_rate": 0.15,
    "holdout": 0.2,              # the newest share of the outcomes the model is tested on before it is trusted
    "min_auc_gain": 0.01,        # held-out AUC over the old score's that the model must show to rank the day
}
DAY_MS = 86_400_000
PRIOR_RATINGS = 2.0              # pseudo-ratings at your overall rate behind an act's own keep rate
RECENT_SPAN = 300.0              # feed cards the moving keep rate looks back over (about a day's rating)

# what a title says about the take (the rated title carries its "(… Remix)", "(Live at …)", "(feat. …)")
TITLE_FLAGS = {
    "live": re.compile(r"\blive\b|\bsession\b|\bacoustic\b|\bdemo\b|\bstripped\b|\bunplugged\b", re.I),
    "instrumental": re.compile(r"\binstrumental\b|\ba ?cappella\b|\bkaraoke\b", re.I),
    "remix": re.compile(r"\bremix\b|\brmx\b|\brework\b|\bre-?edit\b|\bedit\b|\bmix\b|\bversion\b|\bdub\b|\bflip\b|\bbootleg\b", re.I),
    "remaster": re.compile(r"\bremaster(ed)?\b|\banniversary\b|\bdeluxe\b|\bre-?recorded\b|\breissue\b", re.I),
    "feat": re.compile(r"\bfeat\b|\bft\b|\bfeaturing\b", re.I),
}
KINDS = ("direct", "saved", "similar", "genre", "none")


# ---------- the station and the curator, as of any moment ----------

class StationTimeline:
    """All-time plays per act counted only from songs first played before a given moment, and whether a song had
    been played by then. The play history (catalog_history.json) says how often, the scrobble walk
    (catalog_scrobbles.json) says since when; a song the walk has not dated counts as always played. A card kept in
    October is played on the station ever after: without the dates, "the station plays this act" would be learned
    from the keeps it is meant to predict."""

    def __init__(self, rows: list | None = None, first_played: dict[str, list[int]] | None = None):
        first_played = first_played or {}
        parsed = []
        solo: set[str] = set()
        for r in rows or []:
            if not isinstance(r, (list, tuple)) or len(r) < 3:
                continue
            whole = norm(str(r[0] or ""))
            if not whole:
                continue
            parts = [n for c in split_artists(str(r[0]), strict=True) if len(n := norm(c)) > 1 and n != whole]
            if len(parts) < 2:
                parts = []
                solo.add(whole)
            parsed.append((r, whole, parts))
        per_act: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.song_first: dict[str, int] = {}
        for r, whole, parts in parsed:
            try:
                plays = int(r[2] or 0)
            except (TypeError, ValueError):
                continue
            key = _history_key(str(r[0]), str(r[1] or ""))
            span = first_played.get(key)
            first = int(span[0]) * 1000 if span else 0
            self.song_first[key] = first
            for n in {whole, *[p for p in parts if p in solo]}:      # the same crediting as history.StationHistory
                per_act[n].append((first, plays))
        self._first: dict[str, list[int]] = {}
        self._plays: dict[str, list[int]] = {}       # running totals, in first-played order
        for n, songs in per_act.items():
            songs.sort()
            self._first[n] = [f for f, _ in songs]
            total, run = 0, []
            for _, p in songs:
                total += p
                run.append(total)
            self._plays[n] = run

    @classmethod
    def load(cls) -> StationTimeline:
        rows = (read_json(util.DATA_DIR / "catalog_history.json", {}) or {}).get("rows")
        walk = ((read_json(util.DATA_DIR / "catalog_scrobbles.json", {}) or {}).get("scrobbles") or {}).get("tracks")
        return cls(rows if isinstance(rows, list) else [], walk if isinstance(walk, dict) else {})

    def act(self, artist: str | None, at_ms: float) -> tuple[int, int]:
        """(plays, tracks) of the act before `at_ms`: of the best-played act a collaboration credit names."""
        best = (0, 0)
        for n in acts(artist):
            firsts = self._first.get(n)
            if not firsts:
                continue
            i = bisect.bisect_left(firsts, at_ms)
            if i and self._plays[n][i - 1] > best[0]:
                best = (self._plays[n][i - 1], i)
        return best

    def song_played(self, key: str, at_ms: float) -> bool:
        first = self.song_first.get(key)
        return first is not None and first < at_ms


def _history_key(artist: str, title: str) -> str:
    """The card id of a play-history row (catalog.history_key, without importing the catalog and its resolver)."""
    from .models import Item
    return Item(artist=artist, title=title).normalize_credit().key


class Record:
    """Your verdicts on each act so far: keeps, skips, and the newest verdict. Fed in the order the ratings were made."""

    def __init__(self) -> None:
        self.by_act: dict[str, list] = {}     # act → [keeps, skips, last verdict was a keep, skips in a row]
        self.up = 0
        self.down = 0
        self.by_release: dict[tuple[str, str], list[int]] = {}      # (act, release) → [keeps, skips] of its songs
        self.recent = 0.25                    # your keep rate over the feed cards rated lately (a moving average over ~RECENT_SPAN of them)

    @property
    def base(self) -> float:
        return (self.up + 5.0) / (self.up + self.down + 20.0)

    def of(self, artist: str | None) -> list:
        """The record of the act a credit names that you have rated most (the whole credit, or one of its parts)."""
        best = None
        for n in acts(artist):
            r = self.by_act.get(n)
            if r and (best is None or r[0] + r[1] > best[0] + best[1]):
                best = r
        return best or [0, 0, None, 0]

    def of_release(self, artist: str | None, release: str | None) -> list[int]:
        """Your verdicts on the songs of one release so far."""
        return self.by_release.get((norm(artist), norm(release))) or [0, 0] if release else [0, 0]

    def add(self, artist: str | None, kept: bool, *, feed: bool = True, release: str | None = None) -> None:
        if release:
            self.by_release.setdefault((norm(artist), norm(release)), [0, 0])[0 if kept else 1] += 1
        self.up += kept
        self.down += not kept
        if feed:
            self.recent += (float(kept) - self.recent) / RECENT_SPAN
        for n in acts(artist):
            r = self.by_act.setdefault(n, [0, 0, None, 0])
            r[0 if kept else 1] += 1
            r[2] = kept
            r[3] = 0 if kept else r[3] + 1


def library_counts(profile: dict) -> dict[str, int]:
    """Songs each act has in the year playlists (the profile's playlist scan)."""
    out: dict[str, int] = defaultdict(int)
    for e in ((profile.get("youtube") or {}).get("entries") or []):
        for n in acts(e.get("artist")):
            out[n] += 1
    return out


# ---------- one card → its features ----------

def features(*, artist: str | None, title: str | None, sources: list[str], year: int | None, kind: str | None, affinity: float | None,
             key: str | None, at_ms: float, this_year: int, record: Record, library: dict[str, int], kept_since: dict[str, int],
             timeline: StationTimeline, window_years: int = 5, release: str | None = None) -> dict[str, float]:
    """Everything the model may know about a card at `at_ms`. `library` is the playlists as scanned now and
    `kept_since` the keeps made on the site from `at_ms` on (per act): the difference is the library as it was."""
    f: dict[str, float] = {"bias": 1.0}
    # how the feed has been going: the supply of an act's best songs runs down as you rate through it, and nothing
    # else here knows that the same kind of card keeps less well in December than it did in October
    recent = min(0.9, max(0.02, record.recent))
    f["g_rate"] = math.log(recent / (1.0 - recent))
    up, down, last, streak = record.of(artist)
    n = up + down
    base = record.base
    f["a_up"] = math.log1p(up)
    f["a_dn"] = math.log1p(down)
    f["a_rate"] = (up + PRIOR_RATINGS * base) / (n + PRIOR_RATINGS) - base
    if not n:
        f["a_new"] = 1.0
    elif last:
        f["a_lastup"] = 1.0
    else:
        f["a_lastdn"] = 1.0
        f["a_streak"] = min(streak, 10) / 10.0
    # …and with the release: another song of a record you kept from, or skipped from
    rel_up, rel_dn = record.of_release(artist, release)
    if rel_up:
        f["r_up"] = 1.0
    if rel_dn:
        f["r_dn"] = min(4, rel_dn) / 4.0
    lib = max((max(0, library.get(a, 0) - kept_since.get(a, 0)) for a in acts(artist)), default=0)
    f["lib"] = math.log1p(lib)
    if not lib:
        f["lib0"] = 1.0
    plays, tracks = timeline.act(artist, at_ms)
    f["hp"] = math.log10(plays + 1)
    if not plays:
        f["hp0"] = 1.0
    f["trk"] = math.log1p(tracks)
    f["pptrk"] = math.log1p(plays / max(1, tracks))
    if key and timeline.song_played(key, at_ms):
        f["songplayed"] = 1.0
    k = kind if kind in KINDS else "none"
    f["k:" + k] = 1.0
    try:
        f["af"] = float(affinity or 0.0)
    except (TypeError, ValueError):
        f["af"] = 0.0
    if not year:
        f["y_none"] = 1.0
    else:
        age = this_year - int(year)
        if age <= 0:
            f["y_cur"] = 1.0
        f["y_age"] = min(window_years + 1, max(0, age)) / (window_years + 1)
        if age > window_years:
            f["y_old"] = 1.0
    srcs = [s for s in sources or [] if s]
    for s in srcs:
        f["s:" + s] = 1.0
    f["nsrc"] = float(min(4, len(srcs)))
    for name, rx in TITLE_FLAGS.items():
        if title and rx.search(title):
            f["f:" + name] = 1.0
    if len(split_artists(artist, strict=True)) > 1:
        f["collab"] = 1.0
    return f


# ---------- the outcomes: every rated card the history files hold ----------

def _history_rows(history_dir: Path) -> dict[str, dict]:
    """The newest snapshot of every card the feed has shown, by id, with the day of that snapshot."""
    rows: dict[str, dict] = {}
    if not history_dir.exists():
        return rows
    for f in sorted(history_dir.glob("*.json")):
        try:
            date.fromisoformat(f.stem)
        except ValueError:
            continue
        for it in (read_json(f, {}) or {}).get("items") or []:
            if it.get("id"):
                rows[it["id"]] = {**it, "day": f.stem}
    return rows


def outcomes(ratings: dict[str, dict], history_dir: Path, profile: dict, timeline: StationTimeline, *, window_years: int = 5) -> tuple[list[dict], Record, dict[str, int]]:
    """One row per rated card that a history file still describes — {"x": features, "y": kept, "at", "sc": the old
    score it had} — in the order the ratings were made, each with the record, the library and the station as they
    stood just before it. Returns the rows, the record after the last rating and the library counts: what today's
    cards are scored against. Ratings of cards the history no longer holds (and the Catalog tab's) still shape the
    record of their acts."""
    hist = _history_rows(history_dir)
    library = library_counts(profile)
    # the release each rated song sits on, as the resolver's cache knows it
    releases = {k: ((v or {}).get("yt") or {}).get("album") for k, v in (read_json(util.CACHE_DIR / "youtube.json", {}) or {}).items() if k in ratings and isinstance(v, dict)}
    ordered = sorted(((int(r.get("at") or 0), k, r) for k, r in ratings.items() if r.get("decision") in ("up", "down")), key=lambda x: (x[0], x[1]))
    kept_since: dict[str, int] = defaultdict(int)     # keeps from this rating on, per act: taken off the library as scanned today
    for _, _, r in ordered:
        if r["decision"] == "up":
            for a in acts(r.get("artist")):
                kept_since[a] += 1
    record = Record()
    rows: list[dict] = []
    for at, k, r in ordered:
        kept = r["decision"] == "up"
        h = hist.get(k)
        if h and at:
            day = h["day"]
            x = features(artist=r.get("artist") or h.get("a"), title=r.get("title"), sources=h.get("s") or [], year=h.get("y"), kind=h.get("m"),
                         affinity=h.get("af"), key=k, at_ms=at, this_year=int(day[:4]), record=record, library=library, kept_since=kept_since,
                         timeline=timeline, window_years=window_years, release=releases.get(k))
            rows.append({"id": k, "x": x, "y": 1 if kept else 0, "at": at, "sc": float(h.get("sc") or 0.0), "day": day})
        record.add(r.get("artist"), kept, feed=bool(h), release=releases.get(k))
        if kept:
            for a in acts(r.get("artist")):
                kept_since[a] -= 1
    return rows, record, library


# ---------- the fit ----------

def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def fit(rows: list[dict], c: dict, *, now_ms: float) -> dict[str, float]:
    """Logistic regression by Adagrad: {feature: weight}. A feature seen on fewer than `min_count` rows gets none."""
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        for name in r["x"]:
            counts[name] += 1
    names = sorted(n for n, cnt in counts.items() if cnt >= int(c["min_count"]) or ":" not in n)
    index = {n: i for i, n in enumerate(names)}
    half_life = float(c.get("half_life_days") or 0)
    data = []
    for r in rows:
        w = 0.5 ** (max(0.0, (now_ms - r["at"]) / DAY_MS) / half_life) if half_life > 0 else 1.0
        data.append(([index[n] for n in r["x"] if n in index], [v for n, v in r["x"].items() if n in index], r["y"], w))
    weights = [0.0] * len(names)
    grad2 = [1e-8] * len(names)
    lr, l2 = float(c["learning_rate"]), float(c["l2"])
    bias = index.get("bias")
    if bias is not None and data:
        wsum = sum(d[3] for d in data)
        rate = min(0.99, max(0.01, sum(d[2] * d[3] for d in data) / wsum)) if wsum else 0.25
        weights[bias] = math.log(rate / (1.0 - rate))        # start at the base rate: the first epoch then learns the rest
    rng = random.Random(20261204)
    order = list(range(len(data)))
    for _ in range(int(c["epochs"])):
        rng.shuffle(order)
        for j in order:
            idx, vals, y, w = data[j]
            z = 0.0
            for i, v in zip(idx, vals, strict=True):
                z += weights[i] * v
            err = (_sigmoid(z) - y) * w
            for i, v in zip(idx, vals, strict=True):
                g = err * v + (l2 * weights[i] if i != bias else 0.0)
                grad2[i] += g * g
                weights[i] -= lr * g / math.sqrt(grad2[i])
    return {n: weights[i] for n, i in index.items()}


def predict(weights: dict[str, float], x: dict[str, float]) -> float:
    return _sigmoid(sum(weights.get(n, 0.0) * v for n, v in x.items()))


def auc(scores: list[float], labels: list[int]) -> float:
    """The share of (kept, skipped) pairs the scores put in the right order; ties count half. 0.5 without both kinds."""
    pairs = sorted(zip(scores, labels, strict=True))
    pos = sum(labels)
    neg = len(labels) - pos
    if not pos or not neg:
        return 0.5
    rank_sum = 0.0
    i = 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            j += 1
        mid = (i + j + 1) / 2.0                     # the average rank of a run of ties (ranks from 1)
        rank_sum += mid * sum(lbl for _, lbl in pairs[i:j])
        i = j
    return (rank_sum - pos * (pos + 1) / 2.0) / (pos * neg)


def calibration(probs: list[float], labels: list[int], bands: int = 5) -> list[dict]:
    """Held-out cards in `bands` equal groups from the least to the most likely: what the model said, what you did."""
    pairs = sorted(zip(probs, labels, strict=True))
    out = []
    for b in range(bands):
        seg = pairs[len(pairs) * b // bands: len(pairs) * (b + 1) // bands]
        if seg:
            out.append({"n": len(seg), "said": round(sum(p for p, _ in seg) / len(seg), 3), "kept": round(sum(lbl for _, lbl in seg) / len(seg), 3)})
    return out


# ---------- the model a build ranks with ----------

class KeepModel:
    """The fitted weights, with the record, the library and the station as they stand now: `p(item)` is the chance
    the card is kept. `report` is what the log, feed.json and ⚙ → Stats say about how far to trust it."""

    def __init__(self, weights: dict[str, float], record: Record, library: dict[str, int], timeline: StationTimeline, report: dict, *, now_ms: float, window_years: int):
        self.weights = weights
        self.record = record
        self.library = library
        self.timeline = timeline
        self.report = report
        self.now_ms = now_ms
        self.window_years = window_years
        self.base = float(report.get("base") or 0.0)

    def features_of(self, it, today: date | None = None) -> dict[str, float]:
        today = today or date.today()
        year = it.year or (it.release_date.year if it.release_date and it.date_kind == "release" else it.stated_year)
        return features(artist=it.artist, title=it.display_title, sources=it.sources, year=year, kind=it.match_kind, affinity=it.affinity, key=it.key,
                        at_ms=self.now_ms, this_year=today.year, record=self.record, library=self.library, kept_since={}, timeline=self.timeline,
                        window_years=self.window_years, release=(it.youtube or {}).get("album"))

    def p(self, it, today: date | None = None) -> float:
        return round(predict(self.weights, self.features_of(it, today)), 4)

    def why(self, it, today: date | None = None, top: int = 3) -> list[tuple[str, float]]:
        """The features that move this card most, as (name, contribution in log-odds), strongest first."""
        x = self.features_of(it, today)
        parts = [(n, self.weights.get(n, 0.0) * v) for n, v in x.items() if n != "bias"]
        return sorted((p for p in parts if abs(p[1]) >= 0.05), key=lambda p: -abs(p[1]))[:top]


def train(cfg: dict, profile: dict, ratings: dict[str, dict], history_dir: Path, *, now: datetime | None = None) -> KeepModel | None:
    """Fit the keep model on every outcome and say how good it is, or None when it should not rank the day: switched
    off, too few outcomes, or no better on the held-out cards than the score it would replace."""
    c = {**DEFAULTS, **((cfg.get("model") or {}) if isinstance(cfg.get("model"), dict) else {})}
    if not c.get("enabled", True):
        return None
    now = now or datetime.now().astimezone()
    now_ms = now.timestamp() * 1000
    window = util.backfill_years(cfg) or 5
    timeline = StationTimeline.load()
    rows, record, library = outcomes(ratings, history_dir, profile, timeline, window_years=window)
    keeps = sum(r["y"] for r in rows)
    if len(rows) < int(c["min_outcomes"]) or keeps < int(c["min_keeps"]):
        log.info("keep model: %d rated cards with history (%d kept) — not enough to fit (%d and %d wanted); ranking by the score", len(rows), keeps,
                 int(c["min_outcomes"]), int(c["min_keeps"]))
        return None
    # the test before the trust: fit on the older outcomes, score the newest ones it has never seen
    cut = int(len(rows) * (1.0 - float(c["holdout"])))
    head, tail = rows[:cut], rows[cut:]
    trial = fit(head, c, now_ms=float(head[-1]["at"]))
    probs = [predict(trial, r["x"]) for r in tail]
    labels = [r["y"] for r in tail]
    report = {
        "outcomes": len(rows), "kept": keeps, "since": rows[0]["day"], "holdout": len(tail), "holdout_from": tail[0]["day"],
        "auc": round(auc(probs, labels), 3), "auc_score": round(auc([r["sc"] for r in tail], labels), 3),
        "calibration": calibration(probs, labels),
    }
    order = sorted(range(len(tail)), key=lambda i: -probs[i])
    by_score = sorted(range(len(tail)), key=lambda i: -tail[i]["sc"])
    total = max(1, sum(labels))
    half = len(tail) // 2
    report["top_half_keeps"] = round(sum(labels[i] for i in order[:half]) / total, 3)              # of the keeps, the share in the model's better half …
    report["top_half_keeps_score"] = round(sum(labels[i] for i in by_score[:half]) / total, 3)    # … and in the old score's
    if report["auc"] < report["auc_score"] + float(c["min_auc_gain"]):
        log.warning("keep model: held-out AUC %.3f against the score's %.3f on %d cards — not better; ranking by the score", report["auc"], report["auc_score"], len(tail))
        return None
    weights = fit(rows, c, now_ms=now_ms)
    recent = [r for r in rows if now_ms - r["at"] <= 14 * DAY_MS] or tail
    report["base"] = round(sum(r["y"] for r in recent) / len(recent), 4)       # your keep rate of the last two weeks: what "likely" is measured against
    report["features"] = len(weights)
    strongest = sorted(((n, w) for n, w in weights.items() if n != "bias"), key=lambda nw: -abs(nw[1]))[:12]
    report["strongest"] = [[n, round(w, 2)] for n, w in strongest]
    log.info("keep model: fitted on %d rated cards (%d kept) since %s, %d features; held-out AUC %.3f against the score's %.3f on the newest %d "
             "(the model's better half holds %.0f%% of their keeps, the score's %.0f%%); keep rate of the last two weeks %.1f%%", len(rows), keeps, rows[0]["day"],
             len(weights), report["auc"], report["auc_score"], len(tail), report["top_half_keeps"] * 100, report["top_half_keeps_score"] * 100, report["base"] * 100)
    return KeepModel(weights, record, library, timeline, report, now_ms=now_ms, window_years=window)

