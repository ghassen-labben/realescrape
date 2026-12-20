from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from realescrape.adapters.facebook import FacebookAdapter
from realescrape.adapters.tayara import TayaraAdapter
from realescrape.compliance.gate import apply_publish_gate
from realescrape.db.models import Advertiser, CanonicalProperty, RawArtifact, SourceListing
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
    queued_external_ids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ListingPipelineResult:
    canonical_property: CanonicalProperty
    advertiser: Advertiser
    events_emitted: list[str]
    merged_cross_portal: bool
    stale_skipped: bool


def process_tayara_index_artifact(
    session: Session,
    artifact: RawArtifact,
    *,
    adapter: TayaraAdapter | None = None,
) -> IndexPollResult:
    tayara = adapter or TayaraAdapter()
    state = ensure_source_state(session, tayara.source)
    cards = tayara.parse_index(artifact)

    result = IndexPollResult(cards_seen=len(cards))
    watermark_id = state.latest_watermark_external_id
    newest_seen_id: str | None = None
    newest_seen_ts = None

    for card in cards:
        if newest_seen_id is None:
            newest_seen_id = card.external_id
            newest_seen_ts = card.published_at

        if watermark_id and card.external_id == watermark_id:
            result.watermark_hit = True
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
            payload_meta={
                "listed_price_tnd": str(card.listed_price_tnd)
                if card.listed_price_tnd is not None
                else None,
                "published_at": pub_token,
            },
        )
        if job is not None:
            result.detail_jobs_queued += 1
            result.queued_external_ids.append(card.external_id)

    if newest_seen_id:
        state.latest_watermark_external_id = newest_seen_id
        if newest_seen_ts is not None:
            state.latest_watermark_published_at = newest_seen_ts
    session.flush()
    return result


def process_listing_artifact(
    session: Session,
    artifact: RawArtifact,
    *,
    samsar_score_threshold: float = 0.60,
    ocr_provider: OCRProviderProtocol | None = None,
) -> ListingPipelineResult:
    if artifact.source == "tayara":
        candidate = TayaraAdapter().parse_detail(artifact)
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
