from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from realescrape.db.models import CrawlJob, SourceState


def _as_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def ensure_source_state(
    session: Session,
    source: str,
    *,
    min_interval_ms: int = 1500,
) -> SourceState:
    state = session.get(SourceState, source)
    if state is None:
        state = SourceState(
            source=source,
            enabled=True,
            min_interval_ms=min_interval_ms,
            updated_at=datetime.now(UTC),
        )
        session.add(state)
        session.flush()
    return state


def enqueue_job(
    session: Session,
    *,
    source: str,
    job_type: str,
    dedup_key: str,
    target_url: str | None = None,
    external_id: str | None = None,
    priority: int = 100,
    next_eligible_at: datetime | None = None,
    payload_meta: dict[str, Any] | None = None,
    max_attempts: int = 5,
) -> CrawlJob | None:
    ensure_source_state(session, source)
    existing = session.scalar(select(CrawlJob).where(CrawlJob.dedup_key == dedup_key))
    if existing is not None:
        return None
    job = CrawlJob(
        source=source,
        job_type=job_type,
        dedup_key=dedup_key,
        target_url=target_url,
        external_id=external_id,
        priority=priority,
        status="READY",
        next_eligible_at=_as_utc(next_eligible_at),
        payload_meta=payload_meta or {},
        max_attempts=max_attempts,
    )
    try:
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError:
        return None
    return job


def recover_expired_leases(session: Session, *, now: datetime | None = None) -> int:
    current = _as_utc(now)
    expired = session.scalars(
        select(CrawlJob)
        .where(
            and_(
                CrawlJob.status == "LEASED",
                CrawlJob.lease_expires_at.is_not(None),
                CrawlJob.lease_expires_at <= current,
            )
        )
        .with_for_update(skip_locked=True)
    ).all()
    count = 0
    for job in expired:
        job.leased_by = None
        job.lease_expires_at = None
        job.updated_at = current
        if job.attempt_count >= job.max_attempts:
            job.status = "DEAD_LETTER"
            job.last_error = job.last_error or "Lease expired after max_attempts"
        else:
            job.status = "READY"
            job.next_eligible_at = current
        count += 1
    session.flush()
    return count


def lease_ready_jobs(
    session: Session,
    *,
    worker_id: str,
    limit: int = 5,
    lease_seconds: int = 120,
    sources: list[str] | None = None,
    now: datetime | None = None,
) -> list[CrawlJob]:
    current = _as_utc(now)
    source_filters: list[Any] = [
        SourceState.enabled.is_(True),
        or_(SourceState.cooldown_until.is_(None), SourceState.cooldown_until <= current),
        or_(
            SourceState.next_allowed_fetch_at.is_(None),
            SourceState.next_allowed_fetch_at <= current,
        ),
    ]
    job_filters: list[Any] = [
        CrawlJob.status == "READY",
        CrawlJob.next_eligible_at <= current,
    ]
    if sources:
        source_filters.append(SourceState.source.in_(sources))
        job_filters.append(CrawlJob.source.in_(sources))

    eligible_sources = select(SourceState.source).where(and_(*source_filters))
    job_filters.append(CrawlJob.source.in_(eligible_sources))
    candidates = session.scalars(
        select(CrawlJob)
        .where(and_(*job_filters))
        .order_by(
            CrawlJob.priority.asc(), CrawlJob.next_eligible_at.asc(), CrawlJob.created_at.asc()
        )
        .limit(limit * 2)
        .with_for_update(skip_locked=True)
    ).all()

    leased: list[CrawlJob] = []
    for job in candidates:
        if len(leased) >= limit:
            break
        state = session.get(SourceState, job.source, with_for_update=True)
        if state is None or not state.enabled:
            continue
        cooldown = _as_utc(state.cooldown_until) if state.cooldown_until else None
        next_allowed = _as_utc(state.next_allowed_fetch_at) if state.next_allowed_fetch_at else None
        if cooldown is not None and cooldown > current:
            continue
        if next_allowed is not None and next_allowed > current:
            continue

        state.next_allowed_fetch_at = current + timedelta(milliseconds=state.min_interval_ms)
        state.updated_at = current

        job.status = "LEASED"
        job.leased_by = worker_id
        job.lease_expires_at = current + timedelta(seconds=lease_seconds)
        job.attempt_count += 1
        job.updated_at = current
        leased.append(job)

    session.flush()
    return leased


def mark_job_succeeded(session: Session, job: CrawlJob, *, now: datetime | None = None) -> None:
    current = _as_utc(now)
    job.status = "SUCCEEDED"
    job.leased_by = None
    job.lease_expires_at = None
    job.last_error = None
    job.updated_at = current
    session.flush()


def handle_rate_limited(
    session: Session,
    job: CrawlJob,
    retry_after_seconds: int,
    *,
    now: datetime | None = None,
) -> None:
    current = _as_utc(now)
    cooldown_until = current + timedelta(seconds=max(1, retry_after_seconds))
    state = ensure_source_state(session, job.source)
    state.cooldown_until = cooldown_until
    state.throttle_count += 1
    state.updated_at = current

    job.status = "READY"
    job.leased_by = None
    job.lease_expires_at = None
    job.next_eligible_at = cooldown_until
    job.last_error = f"429 rate limited; retry after {retry_after_seconds}s"
    job.updated_at = current
    session.flush()


def handle_access_gate(
    session: Session,
    job: CrawlJob,
    reason: str,
    *,
    now: datetime | None = None,
) -> None:
    current = _as_utc(now)
    pause_source(session, job.source, reason, now=current)
    job.status = "PAUSED"
    job.leased_by = None
    job.lease_expires_at = None
    job.last_error = reason
    job.updated_at = current
    session.flush()


def handle_transient_failure(
    session: Session,
    job: CrawlJob,
    error_msg: str,
    *,
    base_backoff_seconds: float = 5.0,
    max_backoff_seconds: float = 1800.0,
    jitter_ratio: float = 0.25,
    rng: random.Random | None = None,
    now: datetime | None = None,
) -> None:
    current = _as_utc(now)
    state = ensure_source_state(session, job.source)
    state.error_count += 1
    state.updated_at = current

    job.leased_by = None
    job.lease_expires_at = None
    job.last_error = error_msg
    job.updated_at = current

    if job.attempt_count >= job.max_attempts:
        job.status = "DEAD_LETTER"
    else:
        delay = min(
            max_backoff_seconds, base_backoff_seconds * (2 ** max(0, job.attempt_count - 1))
        )
        random_source = rng or random
        jitter = delay * jitter_ratio * random_source.random()
        job.status = "READY"
        job.next_eligible_at = current + timedelta(seconds=delay + jitter)
    session.flush()


def pause_source(
    session: Session,
    source: str,
    reason: str,
    *,
    now: datetime | None = None,
) -> SourceState:
    current = _as_utc(now)
    state = ensure_source_state(session, source)
    state.enabled = False
    state.paused_reason = reason
    state.paused_at = current
    state.updated_at = current
    session.flush()
    return state


def resume_source(
    session: Session,
    source: str,
    *,
    now: datetime | None = None,
) -> SourceState:
    current = _as_utc(now)
    state = ensure_source_state(session, source)
    state.enabled = True
    state.paused_reason = None
    state.paused_at = None
    state.cooldown_until = None
    state.updated_at = current
    # Re-enable paused jobs for this source
    paused_jobs = session.scalars(
        select(CrawlJob).where(and_(CrawlJob.source == source, CrawlJob.status == "PAUSED"))
    ).all()
    for job in paused_jobs:
        job.status = "READY"
        job.next_eligible_at = current
        job.updated_at = current
    session.flush()
    return state
