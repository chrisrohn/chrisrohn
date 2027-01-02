import pytest


@pytest.fixture(autouse=True)
def _listenbrainz_token(monkeypatch):
    """The ListenBrainz metadata lookup needs a token (discovery/years.py lb_identify); the tests' fakes take any."""
    monkeypatch.setenv("LISTENBRAINZ_TOKEN", "test-token")


@pytest.fixture(autouse=True)
def _no_real_source_health(tmp_path, monkeypatch):
    """run_sources remembers when each source last gave something: never in the repository's own cache."""
    from discovery import sources
    monkeypatch.setattr(sources, "HEALTH_PATH", tmp_path / "source_health.json")


@pytest.fixture(autouse=True)
def _no_real_release_evidence(tmp_path, monkeypatch):
    """The station's scrobble log and the day scan decide years and dates: never the repository's own in a test."""
    from discovery import build, release_dates, util

    def asked_and_nobody_knew(items, *a, **k):          # no Deezer or YouTube Music from a build under test
        day = {"at": util.today().isoformat(), "seen": util.today().isoformat(), "dates": {}, "isrc": None}
        util.write_versioned(tmp_path / "release_dates.json", release_dates.SCAN_VERSION, {"rows": {i.key: day for i in items}})
    monkeypatch.setattr(build, "scan_dates", asked_and_nobody_knew)
    monkeypatch.setattr(release_dates, "SCAN_FILE", tmp_path / "release_dates.json")
    monkeypatch.setattr(release_dates, "_PLAYED", {"path": util.DATA_DIR / "catalog_scrobbles.json", "rows": {}})
