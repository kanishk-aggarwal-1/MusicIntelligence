from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.error_handlers import install_error_handlers
from backend.app.routes import ops_routes
from backend.app.services import rate_limit_service
from backend.app.services.metrics_service import (
    get_metrics_snapshot,
    record_job,
    record_job_failure,
    record_request,
    record_timing,
)
from backend.app.services.rate_limit_service import enforce_rate_limit


class _DummyClient:
    host = "127.0.0.1"


class _DummyRequest:
    headers = {}
    client = _DummyClient()


def test_metrics_snapshot_includes_jobs_failures_requests_and_timings():
    record_job("succeeded", "sync_history")
    record_job_failure("sync_history", "RuntimeError")
    record_request("GET", "/ops/health", 200, 0.125)
    record_timing("job.sync_history", 1.5)

    snapshot = get_metrics_snapshot()

    assert snapshot["jobs"]["succeeded"] >= 1
    assert snapshot["jobs"]["sync_history.succeeded"] >= 1
    assert snapshot["job_failures"]["sync_history.RuntimeError"] >= 1
    assert snapshot["requests"]["GET /ops/health"] >= 1
    assert snapshot["request_statuses"]["200"] >= 1
    assert snapshot["timings"]["job.sync_history"]["avg_seconds"] >= 1.5


def test_ops_health_is_liveness_only(client_factory, db_session):
    client = client_factory(ops_routes.router)

    resp = client.get("/ops/health")

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    assert payload["database"]["status"] == "unchecked"
    assert payload["time_utc"]


def test_ops_ready_checks_database(client_factory, db_session):
    client = client_factory(ops_routes.router)
    resp = client.get("/ops/ready")
    assert resp.status_code == 200
    assert resp.json()["database"]["status"] == "ok"


def test_security_and_request_headers_are_added(db_session):
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)

    resp = client.get("/ping")

    assert resp.status_code == 200
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert resp.headers["X-Request-ID"]


def test_rate_limit_returns_retry_after_header(monkeypatch, testing_session_local):
    monkeypatch.setattr(rate_limit_service, "SessionLocal", testing_session_local)
    request = _DummyRequest()
    namespace = "test-rate-limit"
    enforce_rate_limit(request, namespace=namespace, user_id="u1", limit=1, window_seconds=60)

    try:
        enforce_rate_limit(request, namespace=namespace, user_id="u1", limit=1, window_seconds=60)
    except HTTPException as exc:
        assert exc.status_code == 429
        assert exc.headers["Retry-After"]
    else:
        raise AssertionError("Expected rate limit HTTPException")


def test_rate_limit_uses_database_store(monkeypatch, testing_session_local):
    monkeypatch.setattr(rate_limit_service, "SessionLocal", testing_session_local)
    request = _DummyRequest()
    namespace = "test-db-rate-limit"

    rate_limit_service.enforce_rate_limit(
        request, namespace=namespace, user_id="db-user", limit=1, window_seconds=60
    )

    try:
        rate_limit_service.enforce_rate_limit(
            request, namespace=namespace, user_id="db-user", limit=1, window_seconds=60
        )
    except HTTPException as exc:
        assert exc.status_code == 429
    else:
        raise AssertionError("Expected rate limit HTTPException")


def test_sync_all_continues_after_user_db_error(monkeypatch, client_factory, db_session):
    from backend.app.models.listening_history import ListeningHistory
    from backend.app.models.user_session import UserSession
    from backend.app.time_utils import utcnow_naive

    db_session.add_all(
        [UserSession(user_id=u, token="tok", token_info_json="{}") for u in ("u1", "u2")]
    )
    db_session.commit()

    def _sync(db, user_id, tracks):
        if user_id == "u1":
            # A failed flush leaves the session needing a rollback.
            played = utcnow_naive()
            db.add_all(
                [ListeningHistory(user_id="u1", song_id=1, played_at=played) for _ in range(2)]
            )
            db.flush()
        return {"new_songs": 0, "new_history_rows": 0}

    monkeypatch.setattr("backend.app.config.settings.CRON_SECRET", "test-secret")
    monkeypatch.setattr(ops_routes, "load_user_session", lambda db, user_id: {"token": "tok"})
    monkeypatch.setattr(ops_routes, "get_spotify_client", lambda token: object())
    monkeypatch.setattr(ops_routes, "fetch_recent_tracks", lambda sp, **kwargs: [])
    monkeypatch.setattr(ops_routes, "sync_listening_history", _sync)
    monkeypatch.setattr(ops_routes, "enrich_artist_genres", lambda db, sp, **kwargs: None)
    client = client_factory(ops_routes.router)

    response = client.post("/ops/sync-all", headers={"X-Cron-Secret": "test-secret"})

    assert response.status_code == 200
    assert response.json()["synced"] == 1
    assert response.json()["failed"] == 1


def test_cron_endpoints_reject_missing_or_wrong_secret(monkeypatch, client_factory):
    monkeypatch.setattr("backend.app.config.settings.CRON_SECRET", "test-secret")
    client = client_factory(ops_routes.router)

    assert client.post("/ops/sync-all").status_code == 401
    assert client.post("/ops/sync-all", headers={"X-Cron-Secret": "wrong"}).status_code == 401
    assert client.get("/ops/metrics", headers={"X-Cron-Secret": "test-secre"}).status_code == 401
    assert client.get("/ops/metrics", headers={"X-Cron-Secret": "test-secret"}).status_code == 200
