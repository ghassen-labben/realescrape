from __future__ import annotations

import json
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from realescrape.compliance.gate import register_dnc_suppression
from realescrape.config import Settings, get_settings
from realescrape.db.models import (
    Advertiser,
    CanonicalProperty,
    CrawlJob,
    PropertyLifecycleEvent,
    SourceState,
)
from realescrape.db.session import create_db_engine, create_session_factory
from realescrape.extract.unstructured import normalize_tn_phone
from realescrape.fetch.artifacts import store_raw_artifact
from realescrape.frontier.scheduler import pause_source, resume_source
from realescrape.intelligence.anti_samsar import record_samsar_flag
from realescrape.pipeline.orchestrator import process_listing_artifact


class SocialClipIntakeRequest(BaseModel):
    source: Literal["fb_marketplace", "fb_group"]
    external_id: str | None = None
    post_url: str | None = None
    title: str | None = None
    raw_text: str
    phone: str | None = None
    seller_handle: str | None = None
    seller_name: str | None = None
    group_name: str | None = None
    group_id: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    image_phashes: list[str | int] = Field(default_factory=list)
    images_base64: list[str] = Field(default_factory=list)
    published_at: datetime | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class FacebookWebhookIntakeRequest(BaseModel):
    lead_id: str | None = None
    source_url: str | None = None
    title: str | None = None
    message: str = ""
    transaction_type: str | None = None
    property_type: str | None = None
    governorate: str | None = None
    delegation: str | None = None
    price_tnd: Decimal | None = None
    surface_m2: Decimal | None = None
    rooms_code: str | None = None
    phone: str | None = None
    sender_id: str | None = None
    full_name: str | None = None
    image_urls: list[str] = Field(default_factory=list)
    image_phashes: list[str | int] = Field(default_factory=list)
    created_time: datetime | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class SamsarFlagRequest(BaseModel):
    agency_id: str
    notes: str | None = None


class DNCRequest(BaseModel):
    identity_type: Literal["PHONE_E164", "PLATFORM_HANDLE"]
    identity_value: str
    reason: str = "INPDP opt-out"


class PauseSourceRequest(BaseModel):
    reason: str = "Manual operator pause"


class SeedPollRequest(BaseModel):
    poll_id: str | None = None
    max_pages: int = Field(default=1, ge=1, le=20)
    max_detail_jobs: int = Field(default=10, ge=1, le=200)


def _serialize_property(prop: CanonicalProperty, advertiser: Advertiser) -> dict[str, Any]:
    return {
        "id": str(prop.id),
        "advertiser_id": str(advertiser.id),
        "advertiser_classification": advertiser.classification,
        "samsar_score": advertiser.samsar_score,
        "transaction_type": prop.transaction_type,
        "property_type": prop.property_type,
        "governorate": prop.governorate,
        "delegation": prop.delegation,
        "price_tnd": str(prop.price_tnd) if prop.price_tnd is not None else None,
        "last_price_drop_tnd": (
            str(prop.last_price_drop_tnd) if prop.last_price_drop_tnd is not None else None
        ),
        "surface_m2": str(prop.surface_m2) if prop.surface_m2 is not None else None,
        "rooms_code": prop.rooms_code,
        "contact_phone_e164": prop.contact_phone_e164,
        "contact_handle": prop.contact_handle,
        "contact_mode": prop.contact_mode,
        "no_agencies_declared": prop.no_agencies_declared,
        "title": prop.primary_title,
        "primary_source_url": prop.primary_source_url,
        "sources_seen": prop.sources_seen,
        "status": prop.status,
        "quarantine_reason": prop.quarantine_reason,
        "attributes": prop.attributes,
        "first_seen_at": prop.first_seen_at.isoformat(),
        "last_seen_at": prop.last_seen_at.isoformat(),
    }


def create_app(
    *,
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    if session_factory is None:
        engine = create_db_engine(cfg.database_url)
        session_factory = create_session_factory(engine)

    app = FastAPI(title="Realescrape FSBO/FRBO API", version="0.1.0")

    def get_session() -> Generator[Session, None, None]:
        with session_factory() as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/v1/intake/social-clip")
    def intake_social_clip(
        req: SocialClipIntakeRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        body = json.dumps(req.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")
        artifact = store_raw_artifact(
            session,
            source=req.source,
            job_type="CLIP_PARSE",
            body=body,
            content_type="application/json",
            fetch_mode="ASSISTED_CLIP",
            requested_url=req.post_url,
            final_url=req.post_url,
            http_status=200,
            ttl_days=cfg.artifact_ttl_days,
        )
        result = process_listing_artifact(
            session,
            artifact,
            samsar_score_threshold=cfg.samsar_score_threshold,
        )
        return {
            "artifact_id": str(artifact.id),
            "events_emitted": result.events_emitted,
            "merged_cross_portal": result.merged_cross_portal,
            "stale_skipped": result.stale_skipped,
            "lead": _serialize_property(result.canonical_property, result.advertiser),
        }

    @app.post("/api/v1/intake/facebook-webhook")
    def intake_facebook_webhook(
        req: FacebookWebhookIntakeRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        body = json.dumps(req.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")
        artifact = store_raw_artifact(
            session,
            source="fb_lead_webhook",
            job_type="CLIP_PARSE",
            body=body,
            content_type="application/json",
            fetch_mode="WEBHOOK",
            requested_url=req.source_url,
            final_url=req.source_url,
            http_status=200,
            ttl_days=cfg.artifact_ttl_days,
        )
        result = process_listing_artifact(
            session,
            artifact,
            samsar_score_threshold=cfg.samsar_score_threshold,
        )
        return {
            "artifact_id": str(artifact.id),
            "events_emitted": result.events_emitted,
            "merged_cross_portal": result.merged_cross_portal,
            "stale_skipped": result.stale_skipped,
            "lead": _serialize_property(result.canonical_property, result.advertiser),
        }

    @app.get("/api/v1/leads")
    def list_leads(
        governorate: str | None = None,
        delegation: str | None = None,
        transaction_type: str | None = None,
        property_type: str | None = None,
        rooms_code: str | None = None,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        event_type: str | None = None,
        exclude_no_agencies_declared: bool = False,
        limit: int = Query(default=50, ge=1, le=200),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        stmt = (
            select(CanonicalProperty, Advertiser)
            .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
            .where(
                CanonicalProperty.status == "PUBLISHED",
                Advertiser.classification == "PARTICULIER",
            )
        )
        if governorate:
            stmt = stmt.where(CanonicalProperty.governorate == governorate)
        if delegation:
            stmt = stmt.where(func.lower(CanonicalProperty.delegation) == delegation.lower())
        if transaction_type:
            stmt = stmt.where(CanonicalProperty.transaction_type == transaction_type)
        if property_type:
            stmt = stmt.where(CanonicalProperty.property_type == property_type)
        if rooms_code:
            stmt = stmt.where(CanonicalProperty.rooms_code == rooms_code)
        if min_price is not None:
            stmt = stmt.where(CanonicalProperty.price_tnd >= min_price)
        if max_price is not None:
            stmt = stmt.where(CanonicalProperty.price_tnd <= max_price)
        if exclude_no_agencies_declared:
            stmt = stmt.where(CanonicalProperty.no_agencies_declared.is_(False))
        if event_type:
            event_subq = select(PropertyLifecycleEvent.canonical_property_id).where(
                PropertyLifecycleEvent.event_type == event_type
            )
            stmt = stmt.where(CanonicalProperty.id.in_(event_subq))

        rows = session.execute(
            stmt.order_by(CanonicalProperty.last_seen_at.desc()).limit(limit)
        ).all()
        return {
            "count": len(rows),
            "items": [_serialize_property(prop, adv) for prop, adv in rows],
        }

    @app.post("/api/v1/advertisers/{advertiser_id}/flag-samsar")
    def flag_advertiser_samsar(
        advertiser_id: uuid.UUID,
        req: SamsarFlagRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        try:
            adv = record_samsar_flag(
                session,
                advertiser_id=advertiser_id,
                agency_id=req.agency_id,
                notes=req.notes,
                threshold=cfg.samsar_score_threshold,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "advertiser_id": str(adv.id),
            "classification": adv.classification,
            "samsar_score": adv.samsar_score,
            "crowdsourced_samsar_flags": adv.crowdsourced_samsar_flags,
            "reasons": adv.classification_reasons,
        }

    @app.post("/api/v1/compliance/dnc")
    def add_dnc_suppression(
        req: DNCRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        value = req.identity_value.strip()
        if req.identity_type == "PHONE_E164":
            normalized = normalize_tn_phone(value)
            if not normalized:
                raise HTTPException(status_code=422, detail="Invalid Tunisian phone number")
            value = normalized
        entry, suppressed_count = register_dnc_suppression(
            session,
            identity_type=req.identity_type,
            identity_value=value,
            reason=req.reason,
        )
        return {
            "id": str(entry.id),
            "identity_type": entry.identity_type,
            "identity_value": entry.identity_value,
            "suppressed_properties": suppressed_count,
        }

    @app.post("/api/v1/sources/{source}/pause")
    def api_pause_source(
        source: str,
        req: PauseSourceRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        state = pause_source(session, source, req.reason)
        return {
            "source": state.source,
            "enabled": state.enabled,
            "paused_reason": state.paused_reason,
        }

    @app.post("/api/v1/sources/{source}/resume")
    def api_resume_source(
        source: str,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        state = resume_source(session, source)
        return {"source": state.source, "enabled": state.enabled}

    @app.post("/api/v1/sources/tayara/seed-poll")
    def api_seed_tayara_poll(
        req: SeedPollRequest | None = None,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        from realescrape.worker.tayara_poller import seed_tayara_index_poll

        body = req or SeedPollRequest()
        job = seed_tayara_index_poll(
            session,
            poll_id=body.poll_id,
            max_pages=body.max_pages,
            max_detail_jobs=body.max_detail_jobs,
        )
        return {
            "queued": job is not None,
            "job_id": str(job.id) if job is not None else None,
        }

    @app.get("/api/v1/metrics")
    def metrics(session: Session = Depends(get_session)) -> dict[str, Any]:
        now = datetime.now(UTC)
        oldest_ready = session.scalar(
            select(func.min(CrawlJob.next_eligible_at)).where(CrawlJob.status == "READY")
        )
        oldest_age_seconds = 0.0
        if oldest_ready is not None:
            dt = oldest_ready if oldest_ready.tzinfo else oldest_ready.replace(tzinfo=UTC)
            oldest_age_seconds = max(0.0, (now - dt).total_seconds())

        def _count_status(status: str) -> int:
            return int(
                session.scalar(
                    select(func.count(CanonicalProperty.id)).where(
                        CanonicalProperty.status == status
                    )
                )
                or 0
            )

        merged_count = int(
            session.scalar(
                select(func.count(CanonicalProperty.id)).where(
                    CanonicalProperty.source_listings_count > 1
                )
            )
            or 0
        )
        sources = session.scalars(select(SourceState)).all()
        return {
            "oldest_ready_job_age_seconds": round(oldest_age_seconds, 2),
            "published_particulier_leads": _count_status("PUBLISHED"),
            "suppressed_pro_or_samsar_count": _count_status("SUPPRESSED_PRO"),
            "suppressed_dnc_count": _count_status("SUPPRESSED_DNC"),
            "quarantined_count": _count_status("QUARANTINED"),
            "archived_removed_count": _count_status("ARCHIVED_REMOVED"),
            "cross_portal_merged_properties": merged_count,
            "sources": {
                s.source: {
                    "enabled": s.enabled,
                    "paused_reason": s.paused_reason,
                    "error_count": s.error_count,
                    "throttle_count": s.throttle_count,
                    "latest_watermark_external_id": s.latest_watermark_external_id,
                }
                for s in sources
            },
        }

    return app
