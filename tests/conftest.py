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
