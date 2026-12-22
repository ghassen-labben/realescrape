from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from realescrape.config import Settings
from realescrape.db.models import CrawlJob
from realescrape.fetch.http_fetcher import HttpFetcher
from realescrape.worker.portal_poller import (
    JobRunSummary,
    PollCycleSummary,
    PortalPollerWorker,
    schedule_portal_stale_checks,
    seed_portal_index_poll,
)

TAYARA_SOURCE = "tayara"
TAYARA_IMMOBILIER_URL_TEMPLATE = "https://www.tayara.tn/listing/c/immobilier/?page={page}"


def seed_tayara_index_poll(
    session: Session,
    *,
    poll_id: str | None = None,
    max_pages: int = 2,
    max_detail_jobs: int = 20,
    min_interval_ms: int = 1500,
    ignore_watermark: bool = False,
    now: datetime | None = None,
) -> CrawlJob | None:
    return seed_portal_index_poll(
        session,
        TAYARA_SOURCE,
        poll_id=poll_id,
        max_pages=max_pages,
        max_detail_jobs=max_detail_jobs,
        min_interval_ms=min_interval_ms,
        ignore_watermark=ignore_watermark,
        now=now,
    )


def schedule_tayara_stale_checks(
    session: Session,
    *,
    recheck_after_hours: int = 24,
    limit: int = 10,
    now: datetime | None = None,
) -> int:
    return schedule_portal_stale_checks(
        session,
        TAYARA_SOURCE,
        recheck_after_hours=recheck_after_hours,
        limit=limit,
        now=now,
    )


class TayaraPollerWorker(PortalPollerWorker):
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        settings: Settings | None = None,
        fetcher: HttpFetcher | None = None,
        worker_id: str = "tayara-poller-1",
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        super().__init__(
            session_factory,
            sources=[TAYARA_SOURCE],
            settings=settings,
            fetcher=fetcher,
            worker_id=worker_id,
            sleep_fn=sleep_fn,
            now_fn=now_fn,
        )


__all__ = [
    "TAYARA_IMMOBILIER_URL_TEMPLATE",
    "TAYARA_SOURCE",
    "JobRunSummary",
    "PollCycleSummary",
    "TayaraPollerWorker",
    "schedule_tayara_stale_checks",
    "seed_tayara_index_poll",
]
