import pytest

from querycast.config import Settings

# Every env var the Settings model reads (its aliases).
SETTINGS_ENV_VARS = [f.alias for f in Settings.model_fields.values() if f.alias]


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    """Unit tests must not depend on the machine's environment (CI sets real DB passwords)."""
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
