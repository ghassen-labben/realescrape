from __future__ import annotations

import logging
import signal
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, sessionmaker

from realescrape.adapters.base import ListingRemovedOnSourceError
from realescrape.adapters.registry import ALL_PORTAL_SOURCES, get_portal_adapter
from realescrape.config import Settings, get_settings
from realescrape.db.models import CrawlJob, SourceListing, SourceState
from realescrape.fetch.artifacts import store_raw_artifact
from realescrape.fetch.http_fetcher import (
    FetchResult,
    HttpFetcher,
    SourceAccessGateError,
    SourceRateLimitedError,
    TransientFetchError,
)
from realescrape.fetch.ssrf import SSRFBlockedError
from realescrape.frontier.scheduler import (
    enqueue_job,
    ensure_source_state,
    handle_access_gate,
    handle_rate_limited,
    handle_transient_failure,
    lease_ready_jobs,
    mark_job_succeeded,
    recover_expired_leases,
)
from realescrape.pipeline.orchestrator import (
    emit_stale_unsold_events,
    mark_source_listing_removed,
    process_listing_artifact,
    process_portal_index_artifact,
)

logger = logging.getLogger(__name__)


def _as_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def seed_portal_index_poll(
    session: Session,
    source: str,
    *,
    poll_id: str | None = None,
    max_pages: int = 2,
    max_detail_jobs: int = 20,
    min_interval_ms: int | None = None,
    ignore_watermark: bool = False,
    now: datetime | None = None,
) -> CrawlJob | None:
    adapter = get_portal_adapter(source)
    index_url = adapter.build_index_url(1)
    if not index_url:
        return None
    current = _as_utc(now)
    effective_interval = min_interval_ms if min_interval_ms is not None else adapter.min_interval_ms
    state = ensure_source_state(session, source, min_interval_ms=effective_interval)
    state.min_interval_ms = effective_interval
    poll_key = poll_id or current.strftime("%Y%m%dT%H%M%S")
    return enqueue_job(
        session,
        source=source,
        job_type="INDEX_POLL",
        dedup_key=f"{source}:INDEX_POLL:{poll_key}:p1",
        target_url=index_url,
        priority=10,
        next_eligible_at=current,
        payload_meta={
            "page": 1,
            "max_pages": max_pages,
            "max_detail_jobs": max_detail_jobs,
            "poll_id": poll_key,
            "ignore_watermark": ignore_watermark,
        },
    )


def schedule_portal_stale_checks(
    session: Session,
    source: str,
    *,
    recheck_after_hours: int = 24,
    limit: int = 10,
    now: datetime | None = None,
) -> int:
    current = _as_utc(now)
    cutoff = current - timedelta(hours=recheck_after_hours)
    day_key = current.strftime("%Y%m%d")

    listings = session.scalars(
        select(SourceListing)
        .where(
            SourceListing.source == source,
            SourceListing.is_active.is_(True),
            SourceListing.source_url.is_not(None),
            SourceListing.last_fetched_at <= cutoff,
        )
        .order_by(SourceListing.last_fetched_at.asc())
        .limit(limit)
    ).all()

    queued = 0
    for sl in listings:
        job = enqueue_job(
            session,
            source=source,
            job_type="STALE_CHECK",
            dedup_key=f"{source}:STALE_CHECK:{sl.external_id}:{day_key}",
            target_url=sl.source_url,
            external_id=sl.external_id,
            priority=80,
            next_eligible_at=current,
        )
        if job is not None:
            queued += 1
    session.flush()
    return queued


@dataclass(slots=True)
class JobRunSummary:
    job_id: str
    job_type: str
    outcome: str
    source: str = "tayara"
    artifact_id: str | None = None
    canonical_status: str | None = None
    cards_seen: int = 0
    watermark_hit: bool = False
    shops_skipped: int = 0
    detail_jobs_queued: int = 0
    error: str | None = None


@dataclass(slots=True)
class PollCycleSummary:
    jobs_executed: int = 0
    index_jobs_succeeded: int = 0
    detail_jobs_succeeded: int = 0
    stale_checks_succeeded: int = 0
    cards_seen: int = 0
    watermark_hits: int = 0
    shops_skipped: int = 0
    published_particulier: int = 0
    suppressed_pro_or_samsar: int = 0
    suppressed_dnc: int = 0
    quarantined: int = 0
    removed_listings: int = 0
    stale_unsold_events_emitted: int = 0
    rate_limited: int = 0
    paused_on_gate: int = 0
    transient_errors: int = 0
    parser_failures: int = 0
    by_source: dict[str, dict[str, int]] = field(default_factory=dict)
    job_summaries: list[dict[str, Any]] = field(default_factory=list)

    def _bucket(self, source: str) -> dict[str, int]:
        if source not in self.by_source:
            self.by_source[source] = {
                "jobs_executed": 0,
                "cards_seen": 0,
                "shops_skipped": 0,
                "published_particulier": 0,
                "suppressed_pro_or_samsar": 0,
                "quarantined": 0,
                "paused_on_gate": 0,
                "rate_limited": 0,
                "errors": 0,
            }
        return self.by_source[source]

    def record_job(self, item: JobRunSummary) -> None:
        self.jobs_executed += 1
        self.cards_seen += item.cards_seen
        self.shops_skipped += item.shops_skipped
        bucket = self._bucket(item.source)
        bucket["jobs_executed"] += 1
        bucket["cards_seen"] += item.cards_seen
        bucket["shops_skipped"] += item.shops_skipped

        if item.watermark_hit:
            self.watermark_hits += 1

        if item.outcome == "SUCCEEDED":
            if item.job_type == "INDEX_POLL":
                self.index_jobs_succeeded += 1
            elif item.job_type == "DETAIL_FETCH":
                self.detail_jobs_succeeded += 1
            elif item.job_type == "STALE_CHECK":
                self.stale_checks_succeeded += 1
        elif item.outcome == "REMOVED":
            self.removed_listings += 1
            if item.job_type == "STALE_CHECK":
                self.stale_checks_succeeded += 1
            elif item.job_type == "DETAIL_FETCH":
                self.detail_jobs_succeeded += 1
        elif item.outcome == "RATE_LIMITED":
            self.rate_limited += 1
            bucket["rate_limited"] += 1
        elif item.outcome == "PAUSED_ON_GATE":
            self.paused_on_gate += 1
            bucket["paused_on_gate"] += 1
        elif item.outcome == "TRANSIENT_ERROR":
            self.transient_errors += 1
            bucket["errors"] += 1
        elif item.outcome == "PARSER_FAILURE":
            self.parser_failures += 1
            bucket["errors"] += 1

        if item.canonical_status == "PUBLISHED":
            self.published_particulier += 1
            bucket["published_particulier"] += 1
        elif item.canonical_status == "SUPPRESSED_PRO":
            self.suppressed_pro_or_samsar += 1
            bucket["suppressed_pro_or_samsar"] += 1
        elif item.canonical_status == "SUPPRESSED_DNC":
            self.suppressed_dnc += 1
        elif item.canonical_status == "QUARANTINED":
            self.quarantined += 1
            bucket["quarantined"] += 1

        self.job_summaries.append(
            {
                "source": item.source,
                "job_id": item.job_id,
                "job_type": item.job_type,
                "outcome": item.outcome,
                "artifact_id": item.artifact_id,
                "canonical_status": item.canonical_status,
                "cards_seen": item.cards_seen,
                "watermark_hit": item.watermark_hit,
                "shops_skipped": item.shops_skipped,
                "detail_jobs_queued": item.detail_jobs_queued,
                "error": item.error,
            }
        )


class PortalPollerWorker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        sources: Sequence[str] = ALL_PORTAL_SOURCES,
        settings: Settings | None = None,
        fetcher: HttpFetcher | None = None,
        worker_id: str = "portal-poller-1",
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        validated = [s.strip() for s in sources if s.strip()]
        for s in validated:
            get_portal_adapter(s)
        self.sources: list[str] = validated
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.fetcher = fetcher or HttpFetcher(
            timeout_seconds=self.settings.http_timeout_seconds,
            max_bytes=self.settings.http_max_bytes,
            user_agent=self.settings.http_user_agent,
            block_private_ips=self.settings.block_private_ips,
        )
        self.worker_id = worker_id
        self.sleep_fn = sleep_fn
        self.now_fn = now_fn

    def _fetch_target(self, target_url: str) -> tuple[FetchResult | None, Exception | None]:
        try:
            return self.fetcher.fetch(target_url), None
        except Exception as exc:
            return None, exc

    def _persist_fetch_error(
        self,
        session: Session,
        job: CrawlJob,
        exc: Exception,
        *,
        now: datetime,
    ) -> JobRunSummary:
        if isinstance(exc, SourceRateLimitedError):
            handle_rate_limited(session, job, exc.retry_after_seconds, now=now)
            return JobRunSummary(
                source=job.source,
                job_id=str(job.id),
                job_type=job.job_type,
                outcome="RATE_LIMITED",
                error=str(exc),
            )
        if isinstance(exc, (SourceAccessGateError, SSRFBlockedError)):
            handle_access_gate(session, job, str(exc), now=now)
            return JobRunSummary(
                source=job.source,
                job_id=str(job.id),
                job_type=job.job_type,
                outcome="PAUSED_ON_GATE",
                error=str(exc),
            )
        if isinstance(exc, TransientFetchError):
            handle_transient_failure(session, job, str(exc), now=now)
            return JobRunSummary(
                source=job.source,
                job_id=str(job.id),
                job_type=job.job_type,
                outcome="TRANSIENT_ERROR",
                error=str(exc),
            )
        handle_transient_failure(session, job, f"Unexpected fetch error: {exc}", now=now)
        return JobRunSummary(
            source=job.source,
            job_id=str(job.id),
            job_type=job.job_type,
            outcome="TRANSIENT_ERROR",
            error=str(exc),
        )

    def _persist_fetched_result(
        self,
        session: Session,
        job: CrawlJob,
        fetch_res: FetchResult,
        *,
        now: datetime,
    ) -> JobRunSummary:
        adapter = get_portal_adapter(job.source)
        artifact = store_raw_artifact(
            session,
            source=job.source,
            job_type=job.job_type,
            body=fetch_res.body,
            content_type=fetch_res.content_type,
            fetch_mode=adapter.fetch_mode,
            job_id=job.id,
            requested_url=fetch_res.requested_url,
            final_url=fetch_res.final_url,
            http_status=fetch_res.http_status,
            fetched_at=now,
            ttl_days=self.settings.artifact_ttl_days,
        )
        artifact_id_str = str(artifact.id)

        if job.job_type in {"DETAIL_FETCH", "STALE_CHECK"} and fetch_res.http_status in {404, 410}:
            mark_source_listing_removed(
                session,
                source=job.source,
                external_id=job.external_id,
                artifact_id=artifact.id,
                removed_at=now,
            )
            mark_job_succeeded(session, job, now=now)
            return JobRunSummary(
                source=job.source,
                job_id=str(job.id),
                job_type=job.job_type,
                outcome="REMOVED",
                artifact_id=artifact_id_str,
                canonical_status="ARCHIVED_REMOVED",
            )

        if job.job_type == "INDEX_POLL" and fetch_res.http_status >= 400:
            job.status = "FAILED"
            job.leased_by = None
            job.lease_expires_at = None
            job.last_error = f"HTTP {fetch_res.http_status} on INDEX_POLL (artifact={artifact.id})"
            job.updated_at = now
            session.flush()
            return JobRunSummary(
                source=job.source,
                job_id=str(job.id),
                job_type=job.job_type,
                outcome="PARSER_FAILURE",
                artifact_id=artifact_id_str,
                error=job.last_error,
            )

        try:
            with session.begin_nested():
                if job.job_type == "INDEX_POLL":
                    meta = job.payload_meta or {}
                    idx_res = process_portal_index_artifact(
                        session,
                        artifact,
                        adapter=adapter,
                        page=int(meta.get("page", 1)),
                        max_pages=int(meta.get("max_pages", 1)),
                        max_detail_jobs=meta.get("max_detail_jobs"),
                        previous_watermark_id=meta.get("previous_watermark_id"),
                        poll_id=meta.get("poll_id"),
                        ignore_watermark=bool(meta.get("ignore_watermark", False)),
                        now=now,
                    )
                    mark_job_succeeded(session, job, now=now)
                    return JobRunSummary(
                        source=job.source,
                        job_id=str(job.id),
                        job_type=job.job_type,
                        outcome="SUCCEEDED",
                        artifact_id=artifact_id_str,
                        cards_seen=idx_res.cards_seen,
                        watermark_hit=idx_res.watermark_hit,
                        shops_skipped=idx_res.skipped_shops,
                        detail_jobs_queued=idx_res.detail_jobs_queued,
                    )

                try:
                    pipe_res = process_listing_artifact(
                        session,
                        artifact,
                        samsar_score_threshold=self.settings.samsar_score_threshold,
                    )
                except ListingRemovedOnSourceError:
                    mark_source_listing_removed(
                        session,
                        source=job.source,
                        external_id=job.external_id,
                        artifact_id=artifact.id,
                        removed_at=fetch_res.fetched_at,
                    )
                    mark_job_succeeded(session, job, now=now)
                    return JobRunSummary(
                        source=job.source,
                        job_id=str(job.id),
                        job_type=job.job_type,
                        outcome="REMOVED",
                        artifact_id=artifact_id_str,
                        canonical_status="ARCHIVED_REMOVED",
                    )

                mark_job_succeeded(session, job, now=now)
                return JobRunSummary(
                    source=job.source,
                    job_id=str(job.id),
                    job_type=job.job_type,
                    outcome="SUCCEEDED",
                    artifact_id=artifact_id_str,
                    canonical_status=pipe_res.canonical_property.status,
                )
        except Exception as exc:
            # Savepoint rolled back partial entity writes; RawArtifact remains persisted for replay.
            job.status = "FAILED"
            job.leased_by = None
            job.lease_expires_at = None
            job.last_error = f"ParserError (artifact={artifact.id}): {exc}"
            job.updated_at = now
            session.flush()
            return JobRunSummary(
                source=job.source,
                job_id=str(job.id),
                job_type=job.job_type,
                outcome="PARSER_FAILURE",
                artifact_id=artifact_id_str,
                error=job.last_error,
            )

    def _compute_rate_gate_wait(
        self,
        session: Session,
        *,
        now: datetime,
        max_wait_seconds: float,
    ) -> float | None:
        ready_sources = select(CrawlJob.source).where(
            and_(
                CrawlJob.status == "READY",
                CrawlJob.next_eligible_at <= now,
                CrawlJob.source.in_(self.sources),
            )
        )
        states = session.scalars(
            select(SourceState).where(
                and_(
                    SourceState.source.in_(ready_sources),
                    SourceState.enabled.is_(True),
                    or_(SourceState.cooldown_until.is_(None), SourceState.cooldown_until <= now),
                    SourceState.next_allowed_fetch_at.is_not(None),
                    SourceState.next_allowed_fetch_at > now,
                )
            )
        ).all()
        waits: list[float] = []
        for st in states:
            next_allowed = _as_utc(st.next_allowed_fetch_at)
            wait = (next_allowed - now).total_seconds()
            if 0 < wait <= max_wait_seconds:
                waits.append(wait)
        if not waits:
            return None
        return min(waits) + 0.02

    def drain_frontier(
        self,
        *,
        max_jobs: int = 25,
        max_rate_gate_wait_seconds: float = 5.0,
    ) -> PollCycleSummary:
        summary = PollCycleSummary()
        with self.session_factory() as s:
            recover_expired_leases(s, now=_as_utc(self.now_fn()))
            s.commit()

        consecutive_waits = 0
        while summary.jobs_executed < max_jobs:
            now = _as_utc(self.now_fn())
            job_id: uuid.UUID | None = None
            job_source = ""
            target_url: str | None = None
            job_type = ""
            wait_seconds: float | None = None

            with self.session_factory() as s:
                leased = lease_ready_jobs(
                    s,
                    worker_id=self.worker_id,
                    limit=1,
                    sources=self.sources,
                    now=now,
                )
                if leased:
                    job_id = leased[0].id
                    job_source = leased[0].source
                    target_url = leased[0].target_url
                    job_type = leased[0].job_type
                else:
                    wait_seconds = self._compute_rate_gate_wait(
                        s, now=now, max_wait_seconds=max_rate_gate_wait_seconds
                    )
                s.commit()

            if job_id is None:
                if wait_seconds is not None and consecutive_waits < max_jobs * 2:
                    consecutive_waits += 1
                    self.sleep_fn(wait_seconds)
                    continue
                break

            consecutive_waits = 0
            if not target_url:
                with self.session_factory() as s:
                    job = s.get(CrawlJob, job_id)
                    if job is not None:
                        job.status = "FAILED"
                        job.leased_by = None
                        job.lease_expires_at = None
                        job.last_error = "Missing target_url"
                        job.updated_at = _as_utc(self.now_fn())
                    s.commit()
                summary.record_job(
                    JobRunSummary(
                        source=job_source,
                        job_id=str(job_id),
                        job_type=job_type,
                        outcome="PARSER_FAILURE",
                        error="Missing target_url",
                    )
                )
                continue

            fetch_res, fetch_err = self._fetch_target(target_url)
            persist_now = _as_utc(self.now_fn())
            with self.session_factory() as s:
                job = s.get(CrawlJob, job_id)
                if job is None:
                    s.commit()
                    continue
                if fetch_err is not None:
                    item = self._persist_fetch_error(s, job, fetch_err, now=persist_now)
                else:
                    assert fetch_res is not None
                    item = self._persist_fetched_result(s, job, fetch_res, now=persist_now)
                s.commit()
            summary.record_job(item)

        return summary

    def _any_source_enabled(self) -> bool:
        with self.session_factory() as s:
            enabled = s.scalars(
                select(SourceState.source).where(
                    SourceState.source.in_(self.sources),
                    SourceState.enabled.is_(True),
                )
            ).all()
            return bool(enabled)

    def run_poll_cycle(
        self,
        *,
        max_pages: int = 1,
        max_detail_jobs: int = 10,
        max_jobs: int | None = None,
        min_interval_ms: int | None = None,
        poll_id: str | None = None,
        include_stale_checks: bool = True,
        ignore_watermark: bool = False,
    ) -> PollCycleSummary:
        now = _as_utc(self.now_fn())
        with self.session_factory() as s:
            for src in self.sources:
                seed_portal_index_poll(
                    s,
                    src,
                    poll_id=poll_id,
                    max_pages=max_pages,
                    max_detail_jobs=max_detail_jobs,
                    min_interval_ms=min_interval_ms,
                    ignore_watermark=ignore_watermark,
                    now=now,
                )
                if include_stale_checks:
                    schedule_portal_stale_checks(s, src, now=now)
            s.commit()

        effective_max_jobs = (
            max_jobs
            if max_jobs is not None
            else (len(self.sources) * (max_pages + max_detail_jobs + 10))
        )
        summary = self.drain_frontier(max_jobs=effective_max_jobs)

        with self.session_factory() as s:
            summary.stale_unsold_events_emitted = emit_stale_unsold_events(
                s,
                older_than_days=self.settings.stale_unsold_days,
                now=_as_utc(self.now_fn()),
            )
            s.commit()
        return summary

    def run_forever(
        self,
        *,
        interval_seconds: int = 300,
        max_pages: int = 2,
        max_detail_jobs: int = 25,
        max_jobs: int | None = None,
        min_interval_ms: int | None = None,
        include_stale_checks: bool = True,
        backfill_first_cycle: bool = False,
    ) -> None:
        stop = False

        def _handle_signal(_signum: int, _frame: Any) -> None:
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

        first = True
        while not stop:
            use_backfill = first and backfill_first_cycle
            first = False
            summary = self.run_poll_cycle(
                max_pages=max_pages,
                max_detail_jobs=max_detail_jobs,
                max_jobs=max_jobs,
                min_interval_ms=min_interval_ms,
                include_stale_checks=include_stale_checks,
                ignore_watermark=use_backfill,
            )
            logger.info(
                "portal_poll_cycle sources=%s jobs=%s published=%s suppressed_pro=%s "
                "removed=%s paused=%s",
                ",".join(self.sources),
                summary.jobs_executed,
                summary.published_particulier,
                summary.suppressed_pro_or_samsar,
                summary.removed_listings,
                summary.paused_on_gate,
            )
            if summary.paused_on_gate > 0 and not self._any_source_enabled():
                logger.warning("All configured portals paused on access gates; stopping poll loop.")
                break
            for _ in range(max(1, interval_seconds)):
                if stop:
                    break
                self.sleep_fn(1.0)
