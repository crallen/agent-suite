import pytest

from config import load_config
from env import ConfigError

SECRETS = {"SESSION_SECRET": "test-secret", "DATABASE_URL": "sqlite:///:memory:"}


def test_settings_fall_back_to_defaults():
    config = load_config(SECRETS)
    assert config.port == 8080
    assert config.session_ttl_seconds == 3600


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_missing_secret_stops_startup(name):
    environ = {k: v for k, v in SECRETS.items() if k != name}
    with pytest.raises(ConfigError, match=name):
        load_config(environ)


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_blank_secret_stops_startup(name):
    with pytest.raises(ConfigError, match=name):
        load_config({**SECRETS, name: "  "})
