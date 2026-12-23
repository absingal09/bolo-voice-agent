import pytest


@pytest.fixture(autouse=True)
def no_real_key(monkeypatch):
    """The tests are offline. They must pass on a machine without a key, and never use a real one."""
    monkeypatch.setenv("SARVAM_API_KEY", "test")
