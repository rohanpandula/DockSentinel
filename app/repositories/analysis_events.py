from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import and_, case, delete, func, or_

from app.extensions import db
from app.models.events import AnalysisEvent


class AnalysisEventRepository:
    def add(self, event: AnalysisEvent) -> None:
        db.session.add(event)

    def get(self, event_id: int) -> AnalysisEvent | None:
        return db.session.get(AnalysisEvent, event_id)

    def find_duplicate_chunk(self, chunk_hash: str, since: datetime) -> AnalysisEvent | None:
        return AnalysisEvent.query.filter(
            and_(
                AnalysisEvent.chunk_hash == chunk_hash,
                AnalysisEvent.status.notin_(["skipped"]),
                AnalysisEvent.created_at >= since,
            )
        ).first()

    def count_recent_by_container(self, container_id: str, since: datetime) -> int:
        return AnalysisEvent.query.filter(
            and_(
                AnalysisEvent.container_id == container_id,
                AnalysisEvent.status.in_(["analyzed", "parse_error", "llm_error"]),
                AnalysisEvent.created_at >= since,
            )
        ).count()

    def find_alert_duplicate(self, chunk_hash: str, since: datetime) -> AnalysisEvent | None:
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.chunk_hash == chunk_hash,
                    AnalysisEvent.alert_sent.is_(True),
                    AnalysisEvent.created_at >= since,
                )
            )
            .order_by(AnalysisEvent.created_at.desc())
            .first()
        )

    def find_recent_alert_for_container(
        self, container_id: str, classification: str | None, since: datetime
    ) -> AnalysisEvent | None:
        """Most recent *sent* alert for this container with the same classification."""
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.container_id == container_id,
                    AnalysisEvent.classification == classification,
                    AnalysisEvent.alert_sent.is_(True),
                    AnalysisEvent.created_at >= since,
                )
            )
            .order_by(AnalysisEvent.created_at.desc())
            .first()
        )

    def count_recent_alerts(self, since: datetime) -> int:
        return AnalysisEvent.query.filter(
            and_(AnalysisEvent.alert_sent.is_(True), AnalysisEvent.created_at >= since)
        ).count()

    def find_recent_excluded(self, container_id: str, since: datetime) -> AnalysisEvent | None:
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.container_id == container_id,
                    AnalysisEvent.status == "excluded",
                    AnalysisEvent.created_at >= since,
                )
            )
            .order_by(AnalysisEvent.created_at.desc())
            .first()
        )

    def count_container_events(self, container_name: str, statuses: list[str], since: datetime) -> int:
        """Count container lifecycle events (status="container_event") for one
        container NAME whose docker status (die/oom/...) is in `statuses`.
        Keyed by name (not id): a container recreated by compose/`--rm` gets a
        new id every time but keeps its name, and that is still one crash loop."""
        return AnalysisEvent.query.filter(
            and_(
                AnalysisEvent.container_name == container_name,
                AnalysisEvent.status == "container_event",
                AnalysisEvent.matched_keywords.in_(statuses),
                AnalysisEvent.created_at >= since,
            )
        ).count()

    def find_recent_storm_alert(self, container_name: str, since: datetime) -> AnalysisEvent | None:
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.container_name == container_name,
                    AnalysisEvent.status == "container_event",
                    AnalysisEvent.alert_sent.is_(True),
                    AnalysisEvent.created_at >= since,
                )
            )
            .order_by(AnalysisEvent.created_at.desc())
            .first()
        )

    def find_last_analyzed(self, container_id: str, since: datetime) -> AnalysisEvent | None:
        """Most recent LLM-analyzed event for this container id inside the window
        (used by the analysis-level cooldown)."""
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.container_id == container_id,
                    AnalysisEvent.status == "analyzed",
                    AnalysisEvent.created_at >= since,
                )
            )
            .order_by(AnalysisEvent.created_at.desc(), AnalysisEvent.id.desc())
            .first()
        )

    def count_warnings(self, container_name: str, since: datetime) -> int:
        """Warning verdicts (analyzed or inherited via analysis_cooldown) for one
        container NAME inside the window (persistent-warning escalation)."""
        return AnalysisEvent.query.filter(
            and_(
                AnalysisEvent.container_name == container_name,
                AnalysisEvent.status.in_(["analyzed", "analysis_cooldown"]),
                AnalysisEvent.classification == "warning",
                AnalysisEvent.created_at >= since,
            )
        ).count()

    def find_recent_alert_for_name(self, container_name: str, since: datetime) -> AnalysisEvent | None:
        """Most recent *sent* alert of any kind for this container NAME."""
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.container_name == container_name,
                    AnalysisEvent.alert_sent.is_(True),
                    AnalysisEvent.created_at >= since,
                )
            )
            .order_by(AnalysisEvent.created_at.desc())
            .first()
        )

    def find_last_alert_for_name(self, container_name: str) -> AnalysisEvent | None:
        """Most recent *sent* alert for this container NAME, with no time bound."""
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.container_name == container_name,
                    AnalysisEvent.alert_sent.is_(True),
                )
            )
            .order_by(AnalysisEvent.created_at.desc())
            .first()
        )

    def first_warning_after(
        self, container_name: str, after: datetime, exclude_id: int | None = None
    ) -> AnalysisEvent | None:
        """Earliest warning verdict for this container NAME recorded after ``after``.

        Used to measure the quiet gap following an alert: if the next warning
        arrives before a full window has passed, the container never recovered
        and we are still inside the same incident.
        """
        query = AnalysisEvent.query.filter(
            and_(
                AnalysisEvent.container_name == container_name,
                AnalysisEvent.status.in_(["analyzed", "analysis_cooldown"]),
                AnalysisEvent.classification == "warning",
                AnalysisEvent.created_at > after,
            )
        )
        if exclude_id is not None:
            query = query.filter(AnalysisEvent.id != exclude_id)
        return query.order_by(AnalysisEvent.created_at.asc()).first()

    def get_for_window(self, since: datetime) -> list[AnalysisEvent]:
        return (
            AnalysisEvent.query.filter(AnalysisEvent.created_at >= since)
            .order_by(AnalysisEvent.created_at.asc())
            .all()
        )

    def get_window_status_breakdown(self, since: datetime) -> list[tuple]:
        """Aggregated status/classification/alert counts since ``since`` without loading blobs."""
        return (
            db.session.query(
                AnalysisEvent.status,
                AnalysisEvent.classification,
                AnalysisEvent.alert_sent,
                AnalysisEvent.alert_error,
                func.count(AnalysisEvent.id),
            )
            .filter(AnalysisEvent.created_at >= since)
            .group_by(
                AnalysisEvent.status,
                AnalysisEvent.classification,
                AnalysisEvent.alert_sent,
                AnalysisEvent.alert_error,
            )
            .all()
        )

    def get_top_noisy_containers(
        self, since: datetime, statuses: Iterable[str], limit: int = 5
    ) -> list[tuple[str, int]]:
        """Top containers by event count in ``statuses`` since ``since``."""
        status_list = sorted({s for s in statuses if s})
        if not status_list:
            return []
        rows = (
            db.session.query(
                AnalysisEvent.container_name,
                func.count(AnalysisEvent.id),
            )
            .filter(
                and_(
                    AnalysisEvent.created_at >= since,
                    AnalysisEvent.container_name.isnot(None),
                    AnalysisEvent.status.in_(status_list),
                )
            )
            .group_by(AnalysisEvent.container_name)
            .order_by(func.count(AnalysisEvent.id).desc())
            .limit(limit)
            .all()
        )
        return [(str(name), int(cnt)) for name, cnt in rows]

    def get_window_status_counts(self, since: datetime) -> dict[str, int]:
        """Count of events per status since ``since``."""
        rows = (
            db.session.query(
                AnalysisEvent.status,
                func.count(AnalysisEvent.id),
            )
            .filter(AnalysisEvent.created_at >= since)
            .group_by(AnalysisEvent.status)
            .all()
        )
        return {str(status or "unknown"): int(cnt) for status, cnt in rows}

    def get_window_substantive_events(self, since: datetime) -> list[AnalysisEvent]:
        """LLM-analyzed and container lifecycle events since ``since`` (excludes skipped/dedup noise)."""
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.created_at >= since,
                    AnalysisEvent.status.in_(["analyzed", "container_event"]),
                )
            )
            .order_by(AnalysisEvent.created_at.asc())
            .all()
        )

    def get_recent(self, limit: int) -> list[AnalysisEvent]:
        return AnalysisEvent.query.order_by(AnalysisEvent.created_at.desc()).limit(limit).all()

    def get_today(self, today_start: datetime) -> list[AnalysisEvent]:
        return AnalysisEvent.query.filter(AnalysisEvent.created_at >= today_start).all()

    def get_filtered(
        self,
        container: str | None = None,
        classification: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
        sort: str = "-created_at",
    ) -> list[AnalysisEvent]:
        query = AnalysisEvent.query
        if container:
            query = query.filter(AnalysisEvent.container_name == container)
        if classification:
            query = query.filter(AnalysisEvent.classification == classification)
        if start:
            query = query.filter(AnalysisEvent.created_at >= start)
        if end:
            query = query.filter(AnalysisEvent.created_at <= end)
        order_col = (
            AnalysisEvent.created_at.desc()
            if sort.startswith("-")
            else AnalysisEvent.created_at.asc()
        )
        return query.order_by(order_col).limit(limit).offset(offset).all()

    PRUNABLE_STATUSES = frozenset(
        {"skipped", "dedup_skipped", "analysis_cooldown", "rate_limited", "queued", "excluded"}
    )

    def prune(self, older_than: datetime, statuses=None) -> int:
        """Delete low-value rows older than ``older_than``. Never touches analyzed/parse_error/llm_error."""
        wanted = set(statuses) if statuses is not None else set(self.PRUNABLE_STATUSES)
        wanted &= self.PRUNABLE_STATUSES
        if not wanted:
            return 0
        stmt = delete(AnalysisEvent).where(
            and_(AnalysisEvent.status.in_(sorted(wanted)), AnalysisEvent.created_at < older_than)
        )
        result = db.session.execute(stmt)
        db.session.commit()
        return int(result.rowcount or 0)

    def prune_operational(self, older_than: datetime) -> int:
        """Delete old operational noise/error rows while keeping analyzed warnings/criticals
        and alerted lifecycle events."""
        stmt = delete(AnalysisEvent).where(
            and_(
                AnalysisEvent.created_at < older_than,
                or_(
                    AnalysisEvent.status.in_(["llm_error", "parse_error"]),
                    and_(
                        AnalysisEvent.status == "container_event",
                        AnalysisEvent.alert_sent.is_(False),
                    ),
                    and_(
                        AnalysisEvent.status == "analyzed",
                        AnalysisEvent.classification == "noise",
                    ),
                ),
            )
        )
        result = db.session.execute(stmt)
        db.session.commit()
        return int(result.rowcount or 0)

    def reclaim_space(self, max_pages: int = 2000) -> None:
        """Best-effort incremental vacuum on file-backed SQLite databases."""
        engine = db.engine
        if engine.dialect.name != "sqlite":
            return
        db_name = str(engine.url.database or "")
        if not db_name or db_name == ":memory:":
            return
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.exec_driver_sql(f"PRAGMA incremental_vacuum({int(max_pages)})")
        except Exception:
            pass

    def get_today_fleet_rows(self, today_start: datetime) -> list[tuple]:
        """Aggregated counts since ``today_start`` grouped for dashboard fleet + counters."""
        name_expr = func.coalesce(AnalysisEvent.container_name, AnalysisEvent.container_id, "?")
        has_err_expr = case((AnalysisEvent.alert_error.isnot(None), 1), else_=0)
        return (
            db.session.query(
                name_expr,
                AnalysisEvent.status,
                AnalysisEvent.classification,
                AnalysisEvent.alert_sent,
                has_err_expr,
                func.count(AnalysisEvent.id),
                func.max(AnalysisEvent.created_at),
                func.max(AnalysisEvent.container_id),
            )
            .filter(AnalysisEvent.created_at >= today_start)
            .group_by(
                name_expr,
                AnalysisEvent.status,
                AnalysisEvent.classification,
                AnalysisEvent.alert_sent,
                has_err_expr,
            )
            .all()
        )

    def get_today_latest_summaries(self, today_start: datetime) -> dict[str, str]:
        """Newest non-empty summary per container since ``today_start``."""
        name_expr = func.coalesce(AnalysisEvent.container_name, AnalysisEvent.container_id, "?")
        subq = (
            db.session.query(
                name_expr.label("cname"),
                func.max(AnalysisEvent.id).label("max_id"),
            )
            .filter(
                and_(
                    AnalysisEvent.created_at >= today_start,
                    AnalysisEvent.summary.isnot(None),
                    AnalysisEvent.summary != "",
                )
            )
            .group_by(name_expr)
            .subquery()
        )
        rows = (
            db.session.query(subq.c.cname, AnalysisEvent.summary)
            .join(AnalysisEvent, AnalysisEvent.id == subq.c.max_id)
            .all()
        )
        return {str(cname): str(summary) for cname, summary in rows if summary}

    def get_today_attention_events(self, today_start: datetime, limit: int = 25) -> list[AnalysisEvent]:
        """Unalerted critical/warning analyzed events since ``today_start``."""
        return (
            AnalysisEvent.query.filter(
                and_(
                    AnalysisEvent.created_at >= today_start,
                    AnalysisEvent.status == "analyzed",
                    AnalysisEvent.classification.in_(["critical", "warning"]),
                    AnalysisEvent.alert_sent.is_(False),
                )
            )
            .order_by(AnalysisEvent.created_at.desc(), AnalysisEvent.id.desc())
            .limit(limit)
            .all()
        )

    def get_container_funnel_events(
        self, container_name: str, today_start: datetime
    ) -> list[SimpleNamespace]:
        """Lightweight projection for build_funnel() without loading chunk_excerpt blobs."""
        rows = (
            db.session.query(
                AnalysisEvent.status,
                AnalysisEvent.classification,
                AnalysisEvent.alert_sent,
                AnalysisEvent.alert_error,
                AnalysisEvent.created_at,
            )
            .filter(
                and_(
                    AnalysisEvent.created_at >= today_start,
                    or_(
                        AnalysisEvent.container_name == container_name,
                        and_(
                            AnalysisEvent.container_name.is_(None),
                            AnalysisEvent.container_id == container_name,
                        ),
                    ),
                )
            )
            .order_by(AnalysisEvent.created_at.desc(), AnalysisEvent.id.desc())
            .all()
        )
        return [
            SimpleNamespace(
                status=r[0],
                classification=r[1],
                alert_sent=r[2],
                alert_error=r[3],
                created_at=r[4],
            )
            for r in rows
        ]

    def get_latest_container_evidence(
        self, container_name: str, today_start: datetime
    ) -> AnalysisEvent | None:
        """Newest evidence row for a container since ``today_start``."""
        name_filter = and_(
            AnalysisEvent.created_at >= today_start,
            or_(
                AnalysisEvent.container_name == container_name,
                and_(
                    AnalysisEvent.container_name.is_(None),
                    AnalysisEvent.container_id == container_name,
                ),
            ),
        )
        preferred = (
            AnalysisEvent.query.filter(
                and_(
                    name_filter,
                    AnalysisEvent.status.in_(["analyzed", "llm_error", "parse_error", "container_event"]),
                )
            )
            .order_by(AnalysisEvent.created_at.desc(), AnalysisEvent.id.desc())
            .first()
        )
        if preferred is not None:
            return preferred
        return (
            AnalysisEvent.query.filter(name_filter)
            .order_by(AnalysisEvent.created_at.desc(), AnalysisEvent.id.desc())
            .first()
        )

    def get_distinct_container_names(self) -> list[str]:
        return [
            c[0]
            for c in db.session.query(AnalysisEvent.container_name).distinct().all()
            if c[0]
        ]

    def has_recent_throttled(self, container_name: str, since: datetime) -> bool:
        """True if ``container_name`` had rate-limited or queued events at or after ``since``."""
        if not container_name:
            return False
        row = (
            db.session.query(AnalysisEvent.id)
            .filter(
                and_(
                    AnalysisEvent.container_name == container_name,
                    AnalysisEvent.status.in_(("rate_limited", "queued")),
                    AnalysisEvent.created_at >= since,
                )
            )
            .first()
        )
        return row is not None
