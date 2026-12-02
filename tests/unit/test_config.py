import pytest

from querycast.config import ConfigError, Settings


def make(**env) -> Settings:
    # _env_file=None: don't read the developer's .env in unit tests
    return Settings(_env_file=None, **env)


def test_reader_conninfo_enforces_read_only_and_timeout():
    s = make(QC_READER_PASSWORD="pw", QC_READER_STATEMENT_TIMEOUT_MS=1234)
    info = s.reader_conninfo()
    assert info["user"] == "querycast_reader"
    assert "default_transaction_read_only=on" in info["options"]
    assert "statement_timeout=1234" in info["options"]


def test_missing_passwords_raise_clear_errors():
    s = make()
    with pytest.raises(ConfigError, match="QC_READER_PASSWORD"):
        s.reader_conninfo()
    with pytest.raises(ConfigError, match="POSTGRES_PASSWORD"):
        s.admin_conninfo()


def test_secrets_never_appear_in_repr():
    s = make(POSTGRES_PASSWORD="admin-secret", QC_READER_PASSWORD="reader-secret", COFFEE="gsk_x")
    text = repr(s) + str(s.model_dump())
    for secret in ("admin-secret", "reader-secret", "gsk_x"):
        assert secret not in text


def test_llm_key_is_read_from_coffee():
    s = make(COFFEE="gsk_test")
    assert s.llm_api_key is not None
    assert s.llm_api_key.get_secret_value() == "gsk_test"
