"""Regression tests for the 2026-12-09 DockSentinel audit hardening:
1. SQLite WAL + busy_timeout pragmas on file-backed databases.
2. prune_operational() + reclaim_space() clean old operational noise while keeping alerts/warnings/criticals.
3. /api/health returns truthful status ('ok', 'degraded', 'stopped') while preserving schema.
4. TELEGRAM_POLL_ENABLED=false disables polling and TelegramBotService backs off on repeated errors.
5. SentinelService hot-path caching + invalidate_cache() + 200-char skipped chunk_excerpt truncation.
6. Dashboard renders accurately using SQL-aggregated fleet/counts/attention/funnel/evidence queries.
"""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from app import create_app
from app.extensions import db
from app.models import AnalysisEvent, ExclusionRule, SentinelState, Settings
from app.services.telegram_bot import TelegramBotService
from app.time_utils import utcnow_naive


def _build_app(tmp_path, monkeypatch, *, testing: bool = True):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'audit.db'}")
    monkeypatch.setenv("RUNTIME_LOCK_PATH", str(tmp_path / "runtime.lock"))
    monkeypatch.setenv("START_COORDINATOR", "false")
    monkeypatch.setenv("TESTING", "true" if testing else "false")
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    return create_app()


def test_sqlite_wal_and_busy_timeout_enabled_on_file_db(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        mode = db.session.execute(db.text("PRAGMA journal_mode")).scalar()
        busy = db.session.execute(db.text("PRAGMA busy_timeout")).scalar()
        assert str(mode).lower() == "wal"
        assert int(busy) >= 5000


def test_prune_operational_and_reclaim_space(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        repo = app.extensions["services"].event_repo
        old = utcnow_naive() - timedelta(days=30)
        recent = utcnow_naive() - timedelta(days=1)

        # Should be pruned by prune_operational
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="llm_error", created_at=old))
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="parse_error", created_at=old))
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="container_event", alert_sent=False, created_at=old))
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="analyzed", classification="noise", created_at=old))

        # Should be preserved
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="analyzed", classification="warning", created_at=old))
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="analyzed", classification="critical", created_at=old))
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="container_event", alert_sent=True, created_at=old))
        db.session.add(AnalysisEvent(container_id="c", container_name="n", status="llm_error", created_at=recent))
        db.session.commit()

        deleted = repo.prune_operational(utcnow_naive() - timedelta(days=14))
        assert deleted == 4
        remaining = AnalysisEvent.query.all()
        assert len(remaining) == 4
        assert {(e.status, e.classification, e.alert_sent) for e in remaining} == {
            ("analyzed", "warning", False),
            ("analyzed", "critical", False),
            ("container_event", None, True),
            ("llm_error", None, False),
        }
        repo.reclaim_space()


def test_health_reports_truthful_status(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    client = app.test_client()

    # Fresh DB starts stopped until enabled
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.get_json()["status"] == "stopped"

    with app.app_context():
        state = SentinelState.singleton()
        state.enabled = True
        state.runtime_status = "running"
        db.session.commit()

    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.get_json()["status"] == "ok"

    with app.app_context():
        state = SentinelState.singleton()
        state.runtime_status = "degraded"
        state.llm_failure_count = 3
        state.last_error = "No route to host"
        db.session.commit()

    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.get_json()
    assert body["status"] == "degraded"
    assert body["runtime"]["llm_failure_count"] == 3


def test_telegram_poll_disabled_and_loop_exponential_backoff(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        app.config["TESTING"] = False
        svc = app.extensions["services"]
        coord = svc.coordinator
        coord.telegram_bot = MagicMock()
        monkeypatch.setenv("TELEGRAM_POLL_ENABLED", "false")
        # Avoid spinning real docker threads in unit test
        monkeypatch.setattr("app.services.coordinator.DockerWatcher", MagicMock())
        monkeypatch.setattr("app.services.coordinator.BackgroundScheduler", MagicMock())
        coord._start_health_monitor = MagicMock()
        assert coord.start() is True
        coord.telegram_bot.start.assert_not_called()
        coord.stop()

    # Verify TelegramBotService._loop exponential backoff on consecutive 409 errors
    notifier = MagicMock()
    notifier.get_updates.side_effect = RuntimeError("HTTP 409 conflict")
    settings_repo = MagicMock()
    settings_repo.get.return_value = SimpleNamespace(telegram_token="123:abc", telegram_chat_id="1")
    bot = TelegramBotService(
        app=app,
        notifier=notifier,
        settings_repo=settings_repo,
        event_repo=MagicMock(),
        issue_repo=MagicMock(),
        prompt_repo=MagicMock(),
        llm_call_service=MagicMock(),
    )
    waits: list[float] = []

    class _StopAfterThree:
        def __init__(self):
            self.n = 0

        def is_set(self):
            return self.n >= 3

        def wait(self, sec):
            waits.append(sec)
            self.n += 1
            return self.n >= 3

    bot._stop = _StopAfterThree()
    bot._loop()
    assert waits == [5, 10, 20]


def test_sentinel_hot_cache_and_skipped_excerpt_truncation(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        svc = app.extensions["services"]
        sentinel = svc.sentinel
        # Test hot-path caching explicitly outside TESTING bypass
        monkeypatch.setattr(sentinel, "_is_testing_env", lambda: False)
        assert sentinel.is_excluded_container("normal-app") is False

        svc.exclusion_repo.add(ExclusionRule(container_pattern="noisy", enabled=True))
        db.session.commit()
        # Still cached within 5s window until invalidated
        assert sentinel.is_excluded_container("noisy-app") is False
        sentinel.invalidate_cache()
        assert sentinel.is_excluded_container("noisy-app") is True

        long_noise = "just routine info " * 30  # > 500 chars
        ev = sentinel.process_chunk(
            container_id="c1",
            container_name="web",
            chunk_text=long_noise,
        )
        assert ev.status == "skipped"
        assert len(ev.chunk_excerpt) == 200


def test_dashboard_sql_aggregates_render_expected_sections(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        now = utcnow_naive()
        db.session.add_all([
            AnalysisEvent(
                container_id="cid-web",
                container_name="web",
                status="analyzed",
                classification="critical",
                summary="boom critical",
                chunk_excerpt="traceback...",
                alert_sent=False,
                created_at=now,
            ),
            AnalysisEvent(
                container_id="cid-web",
                container_name="web",
                status="skipped",
                classification="noise",
                chunk_excerpt="routine",
                alert_sent=False,
                created_at=now,
            ),
            AnalysisEvent(
                container_id="cid-db",
                container_name="db",
                status="llm_error",
                chunk_excerpt="timeout",
                alert_sent=False,
                created_at=now,
            ),
        ])
        db.session.commit()

    client = app.test_client()
    resp = client.get("/dashboard?container=web")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "boom critical" in html
    assert "web" in html
    assert "db" in html


def test_settings_and_reports_sql_aggregates_match_window(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        now = utcnow_naive()
        db.session.add_all([
            AnalysisEvent(
                container_id="cid-a",
                container_name="alpha",
                status="skipped",
                classification="noise",
                created_at=now,
            ),
            AnalysisEvent(
                container_id="cid-a",
                container_name="alpha",
                status="dedup_skipped",
                classification="noise",
                created_at=now,
            ),
            AnalysisEvent(
                container_id="cid-b",
                container_name="beta",
                status="analyzed",
                classification="critical",
                summary="crit",
                alert_sent=True,
                created_at=now,
            ),
            AnalysisEvent(
                container_id="cid-c",
                container_name="gamma",
                status="analyzed",
                classification="warning",
                summary="warn",
                alert_sent=False,
                alert_error="muted until tomorrow",
                created_at=now,
            ),
            AnalysisEvent(
                container_id="cid-b",
                container_name="beta",
                status="container_event",
                classification="critical",
                summary="restart storm",
                alert_sent=True,
                created_at=now,
            ),
        ])
        db.session.commit()

    client = app.test_client()
    r_settings = client.get("/settings")
    assert r_settings.status_code == 200
    assert "alpha" in r_settings.get_data(as_text=True)

    r_reports = client.get("/reports")
    assert r_reports.status_code == 200
    assert "alpha" in r_reports.get_data(as_text=True)


def test_briefing_generate_report_uses_sql_counts(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        now = utcnow_naive()
        db.session.add_all([
            AnalysisEvent(container_id="cid-1", container_name="app1", status="skipped", created_at=now),
            AnalysisEvent(container_id="cid-1", container_name="app1", status="queued", created_at=now),
            AnalysisEvent(
                container_id="cid-2",
                container_name="app2",
                status="analyzed",
                classification="warning",
                summary="pool near limit",
                created_at=now,
            ),
        ])
        db.session.commit()

        svc = app.extensions["services"]
        captured = {}

        def _fake_call(*, config, messages, max_tokens, temperature):
            captured["messages"] = messages
            return SimpleNamespace(content="## Executive Summary\nAll good.", model="test-model")

        monkeypatch.setattr(svc.llm_call, "call", _fake_call)
        report = svc.briefing.generate_report()
        assert report.status == "generated"
        user_msg = captured["messages"][1]["content"]
        assert "chunks seen: 3; analysed by LLM: 1" in user_msg
        assert "queued=1, skipped=1" in user_msg


def test_glob_and_substring_exclusion_rules(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        svc = app.extensions["services"]
        svc.exclusion_repo.add(ExclusionRule(container_pattern="mozart*", enabled=True))
        svc.exclusion_repo.add(ExclusionRule(container_pattern="redis", enabled=True))
        db.session.commit()
        svc.sentinel.invalidate_cache()

        assert svc.sentinel.is_excluded_container("mozart-monitor") is True
        assert svc.sentinel.is_excluded_container("MOZART-worker") is True
        assert svc.sentinel.is_excluded_container("not-mozart-monitor") is False
        assert svc.sentinel.is_excluded_container("my-redis-proxy") is True
        assert svc.sentinel.is_excluded_container("my-ollama-proxy") is True
        assert svc.sentinel.is_excluded_container("nginx") is False


def test_test_llm_resets_degraded_runtime_state(tmp_path, monkeypatch):
    app = _build_app(tmp_path, monkeypatch)
    with app.app_context():
        state = SentinelState.singleton()
        state.enabled = True
        state.runtime_status = "degraded"
        state.llm_failure_count = 42
        state.last_error = "[Errno 113] No route to host"
        db.session.commit()

        svc = app.extensions["services"]
        svc.llm_call._client = SimpleNamespace(
            complete=lambda **kwargs: SimpleNamespace(content="pong", model="m", latency_ms=10, usage={})
        )

    client = app.test_client()
    r = client.post("/api/settings/test-llm")
    assert r.status_code == 200
    assert r.get_json()["ok"] is True

    h = client.get("/api/health").get_json()
    assert h["status"] == "ok"
    assert h["runtime"]["runtime_status"] == "running"
    assert h["runtime"]["llm_failure_count"] == 0
    assert h["runtime"]["last_error"] is None
    assert h["runtime"]["llm_last_test_ok_at"] is not None
