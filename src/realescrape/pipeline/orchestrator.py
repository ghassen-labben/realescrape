from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from realescrape.adapters.base import PortalAdapter
from realescrape.adapters.facebook import FacebookAdapter
from realescrape.adapters.registry import ALL_PORTAL_SOURCES, get_portal_adapter
from realescrape.adapters.tayara import TayaraAdapter
from realescrape.compliance.gate import apply_publish_gate
from realescrape.db.models import (
    Advertiser,
    CanonicalProperty,
    PropertyLifecycleEvent,
    RawArtifact,
    SourceListing,
)
from realescrape.extract.images import OCRProviderProtocol
from realescrape.frontier.scheduler import enqueue_job, ensure_source_state
from realescrape.intelligence.anti_samsar import (
    evaluate_and_update_advertiser,
    resolve_or_create_advertiser,
)
from realescrape.intelligence.dedup import upsert_and_deduplicate
from realescrape.normalize.normalizer import normalize_candidate


@dataclass(slots=True)
class IndexPollResult:
    cards_seen: int = 0
    watermark_hit: bool = False
    skipped_shops: int = 0
    skipped_unchanged: int = 0
    detail_jobs_queued: int = 0
    next_page_queued: bool = False
    queued_external_ids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ListingPipelineResult:
    canonical_property: CanonicalProperty
    advertiser: Advertiser
    events_emitted: list[str]
    merged_cross_portal: bool
    stale_skipped: bool


def process_portal_index_artifact(
    session: Session,
    artifact: RawArtifact,
    *,
    adapter: PortalAdapter | None = None,
    page: int = 1,
    max_pages: int = 1,
    max_detail_jobs: int | None = None,
    previous_watermark_id: str | None = None,
    poll_id: str | None = None,
    ignore_watermark: bool = False,
    now: datetime | None = None,
) -> IndexPollResult:
    portal_adapter = adapter or get_portal_adapter(artifact.source)
    state = ensure_source_state(
        session, portal_adapter.source, min_interval_ms=portal_adapter.min_interval_ms
    )
    cards = portal_adapter.parse_index(artifact)
    scheduled_at = now or artifact.fetched_at

    result = IndexPollResult(cards_seen=len(cards))
    effective_watermark_id = (
        None
        if ignore_watermark
        else (previous_watermark_id if page > 1 else state.latest_watermark_external_id)
    )
    newest_seen_id: str | None = None
    newest_seen_ts = None
    budget_exhausted = False

    for card in cards:
        if not card.is_promoted and newest_seen_id is None:
            newest_seen_id = card.external_id
            newest_seen_ts = card.published_at

        if (
            not card.is_promoted
            and effective_watermark_id
            and card.external_id == effective_watermark_id
        ):
            result.watermark_hit = True
            break

        if max_detail_jobs is not None and result.detail_jobs_queued >= max_detail_jobs:
            budget_exhausted = True
            break

        if card.is_shop:
            result.skipped_shops += 1
            continue

        existing = session.scalar(
            select(SourceListing).where(
                SourceListing.source == card.source,
                SourceListing.external_id == card.external_id,
            )
        )
        if existing is not None and existing.listed_price_tnd == card.listed_price_tnd:
            result.skipped_unchanged += 1
            continue

        price_token = str(card.listed_price_tnd) if card.listed_price_tnd is not None else "none"
        pub_token = card.published_at.isoformat() if card.published_at else "none"
        dedup_key = f"{card.source}:DETAIL:{card.external_id}:{price_token}:{pub_token}"
        job = enqueue_job(
            session,
            source=card.source,
            job_type="DETAIL_FETCH",
            dedup_key=dedup_key,
            target_url=card.detail_url,
            external_id=card.external_id,
            priority=20,
            next_eligible_at=scheduled_at,
            payload_meta={
                "listed_price_tnd": (
                    str(card.listed_price_tnd) if card.listed_price_tnd is not None else None
                ),
                "published_at": pub_token,
            },
        )
        if job is not None:
            result.detail_jobs_queued += 1
            result.queued_external_ids.append(card.external_id)

    if page == 1 and newest_seen_id:
        state.latest_watermark_external_id = newest_seen_id
        if newest_seen_ts is not None:
            state.latest_watermark_published_at = newest_seen_ts

    if cards and not result.watermark_hit and not budget_exhausted and page < max_pages:
        remaining_details = (
            None if max_detail_jobs is None else max(0, max_detail_jobs - result.detail_jobs_queued)
        )
        if remaining_details is None or remaining_details > 0:
            next_page = page + 1
            next_url = portal_adapter.build_index_url(next_page)
            if next_url:
                active_poll_id = poll_id or str(artifact.id)
                next_job = enqueue_job(
                    session,
                    source=portal_adapter.source,
                    job_type="INDEX_POLL",
                    dedup_key=f"{portal_adapter.source}:INDEX_POLL:{active_poll_id}:p{next_page}",
                    target_url=next_url,
                    priority=15,
                    next_eligible_at=scheduled_at,
                    payload_meta={
                        "page": next_page,
                        "max_pages": max_pages,
                        "max_detail_jobs": remaining_details,
                        "previous_watermark_id": effective_watermark_id,
                        "poll_id": active_poll_id,
                        "ignore_watermark": ignore_watermark,
                    },
                )
                result.next_page_queued = next_job is not None

    session.flush()
    return result


def process_tayara_index_artifact(
    session: Session,
    artifact: RawArtifact,
    *,
    adapter: TayaraAdapter | None = None,
    page: int = 1,
    max_pages: int = 1,
    max_detail_jobs: int | None = None,
    previous_watermark_id: str | None = None,
    poll_id: str | None = None,
    ignore_watermark: bool = False,
    now: datetime | None = None,
) -> IndexPollResult:
    return process_portal_index_artifact(
        session,
        artifact,
        adapter=adapter or TayaraAdapter(),
        page=page,
        max_pages=max_pages,
        max_detail_jobs=max_detail_jobs,
        previous_watermark_id=previous_watermark_id,
        poll_id=poll_id,
        ignore_watermark=ignore_watermark,
        now=now,
    )


def mark_source_listing_removed(
    session: Session,
    *,
    source: str,
    external_id: str | None,
    artifact_id: uuid.UUID | None = None,
    removed_at: datetime | None = None,
) -> CanonicalProperty | None:
    if not external_id:
        return None
    listing = session.scalar(
        select(SourceListing).where(
            SourceListing.source == source,
            SourceListing.external_id == external_id,
        )
    )
    if listing is None:
        return None

    ts = removed_at or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)

    listing.is_active = False
    if artifact_id is not None:
        listing.latest_artifact_id = artifact_id
    listing.last_fetched_at = ts
    session.flush()

    prop = session.get(CanonicalProperty, listing.canonical_property_id)
    if prop is None:
        session.flush()
        return None

    active_remaining = session.scalar(
        select(func.count(SourceListing.id)).where(
            SourceListing.canonical_property_id == prop.id,
            SourceListing.is_active.is_(True),
        )
    )
    if not active_remaining and prop.status != "ARCHIVED_REMOVED":
        prop.status = "ARCHIVED_REMOVED"
        session.add(
            PropertyLifecycleEvent(
                canonical_property_id=prop.id,
                event_type="REMOVED",
                old_price_tnd=prop.price_tnd,
                details={"source": source, "external_id": external_id},
                occurred_at=ts,
            )
        )
    session.flush()
    return prop


def emit_stale_unsold_events(
    session: Session,
    *,
    older_than_days: int = 21,
    now: datetime | None = None,
) -> int:
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    cutoff = current - timedelta(days=older_than_days)

    already_emitted = select(PropertyLifecycleEvent.canonical_property_id).where(
        PropertyLifecycleEvent.event_type == "STALE_UNSOLD"
    )
    stale_props = session.scalars(
        select(CanonicalProperty).where(
            CanonicalProperty.status == "PUBLISHED",
            func.coalesce(CanonicalProperty.source_published_at, CanonicalProperty.first_seen_at)
            <= cutoff,
            CanonicalProperty.id.notin_(already_emitted),
        )
    ).all()

    for prop in stale_props:
        session.add(
            PropertyLifecycleEvent(
                canonical_property_id=prop.id,
                event_type="STALE_UNSOLD",
                new_price_tnd=prop.price_tnd,
                details={"older_than_days": older_than_days},
                occurred_at=current,
            )
        )
    session.flush()
    return len(stale_props)


def process_listing_artifact(
    session: Session,
    artifact: RawArtifact,
    *,
    samsar_score_threshold: float = 0.60,
    ocr_provider: OCRProviderProtocol | None = None,
) -> ListingPipelineResult:
    if artifact.source in ALL_PORTAL_SOURCES:
        candidate = get_portal_adapter(artifact.source).parse_detail(artifact)
    elif artifact.source == "fb_lead_webhook":
        candidate = FacebookAdapter().parse_lead_webhook(artifact)
    elif artifact.source in {"fb_marketplace", "fb_group"}:
        candidate = FacebookAdapter().parse_social_clip(artifact)
    else:
        raise ValueError(f"Unsupported listing source: {artifact.source!r}")

    normalized = normalize_candidate(candidate, ocr_provider=ocr_provider)

    advertiser = resolve_or_create_advertiser(
        session,
        phone_e164=normalized.phone_e164,
        platform_handle=normalized.platform_handle,
        display_name=normalized.seller_name,
        portal_ad_count=normalized.portal_ad_count,
        seen_at=normalized.fetched_at,
    )
    outcome = upsert_and_deduplicate(
        session,
        normalized,
        advertiser,
        artifact_id=artifact.id,
    )
    if not outcome.stale_skipped:
        advertiser = evaluate_and_update_advertiser(
            session,
            advertiser,
            is_shop=normalized.is_shop,
            portal_ad_count=normalized.portal_ad_count,
            threshold=samsar_score_threshold,
        )
        apply_publish_gate(session, outcome.canonical_property, advertiser)

    return ListingPipelineResult(
        canonical_property=outcome.canonical_property,
        advertiser=advertiser,
        events_emitted=outcome.events_emitted,
        merged_cross_portal=outcome.merged_cross_portal,
        stale_skipped=outcome.stale_skipped,
    )
