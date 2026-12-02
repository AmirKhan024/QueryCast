from fastapi.testclient import TestClient

from querycast import __version__
from querycast.api import main
from querycast.config import Settings, get_settings


def client_with(settings: Settings) -> TestClient:
    main.app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(main.app)


def test_health_needs_no_dependencies():
    r = TestClient(main.app).get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__}


def test_ready_returns_503_without_leaking_details(monkeypatch):
    def boom(_settings):
        raise ConnectionError("password=hunter2 host=secret-host")

    monkeypatch.setattr(main.db, "ping", boom)
    try:
        r = client_with(Settings(_env_file=None, QC_READER_PASSWORD="x")).get("/ready")
    finally:
        main.app.dependency_overrides.clear()
    assert r.status_code == 503
    assert "hunter2" not in r.text
    assert "secret-host" not in r.text


def test_ready_ok_when_database_reachable(monkeypatch):
    monkeypatch.setattr(main.db, "ping", lambda _s: None)
    try:
        r = client_with(Settings(_env_file=None)).get("/ready")
    finally:
        main.app.dependency_overrides.clear()
    assert r.status_code == 200
    assert r.json()["database"] == "ok"
