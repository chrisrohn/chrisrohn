import pytest


@pytest.fixture(autouse=True)
def _listenbrainz_token(monkeypatch):
    """The ListenBrainz metadata lookup needs a token (discovery/years.py lb_identify); the tests' fakes take any."""
    monkeypatch.setenv("LISTENBRAINZ_TOKEN", "test-token")
