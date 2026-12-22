from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, type_coerce
from sqlalchemy.dialects.postgresql import JSONB as PG_JSONB
from sqlalchemy.orm import Session, sessionmaker

from realescrape.compliance.gate import register_dnc_suppression
from realescrape.config import Settings, get_settings
from realescrape.db.models import (
    Advertiser,
    CanonicalProperty,
    CrawlJob,
    PropertyLifecycleEvent,
    PropertyPhoto,
    SourceListing,
    SourceState,
)
from realescrape.db.session import create_db_engine, create_session_factory
from realescrape.extract.unstructured import normalize_governorate, normalize_tn_phone
from realescrape.fetch.artifacts import store_raw_artifact
from realescrape.frontier.scheduler import pause_source, resume_source
from realescrape.intelligence.anti_samsar import record_samsar_flag
from realescrape.pipeline.orchestrator import process_listing_artifact

ALLOWED_FEATURE_FILTERS = frozenset(
    {"titre_bleu", "elevator", "central_heating", "air_conditioning", "pool"}
)
_ROOMS_SPACE_RE = re.compile(r"^s[\s+]+([0-6])$", re.IGNORECASE)

SortOption = Literal[
    "newest",
    "oldest",
    "price_asc",
    "price_desc",
    "surface_desc",
    "surface_asc",
    "price_drop_desc",
    "samsar_score_asc",
]


def _parse_multi_param(values: list[str] | None) -> list[str]:
    if not values:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        for part in raw.split(","):
            item = part.strip()
            if item and item not in seen:
                seen.add(item)
                result.append(item)
    return result


def _normalize_rooms_code(raw: str) -> str:
    cleaned = raw.strip()
    m = _ROOMS_SPACE_RE.match(cleaned)
    if m:
        return f"S+{m.group(1)}"
    return cleaned.upper()


def _normalize_dt_for_dialect(dt: datetime, dialect_name: str) -> datetime:
    aware = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    if dialect_name == "sqlite":
        return aware.replace(tzinfo=None)
    return aware


def _build_feature_clause(feature_name: str, dialect_name: str) -> Any:
    if dialect_name == "postgresql":
        return type_coerce(CanonicalProperty.attributes, PG_JSONB).contains({feature_name: True})
    return func.json_extract(CanonicalProperty.attributes, f"$.{feature_name}") == 1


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


class BulkSocialClipIntakeRequest(BaseModel):
    clips: list[SocialClipIntakeRequest] = Field(min_length=1, max_length=50)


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
    ignore_watermark: bool = False


def _serialize_property(
    prop: CanonicalProperty,
    advertiser: Advertiser,
    *,
    lifecycle_events: list[str] | None = None,
    thumbnail_url: str | None = None,
) -> dict[str, Any]:
    price_per_m2: str | None = None
    if prop.price_tnd is not None and prop.surface_m2 is not None and prop.surface_m2 > 0:
        price_per_m2 = str((prop.price_tnd / prop.surface_m2).quantize(Decimal("0.01")))
    return {
        "id": str(prop.id),
        "advertiser_id": str(advertiser.id),
        "advertiser_display_name": advertiser.display_name,
        "advertiser_classification": advertiser.classification,
        "samsar_score": advertiser.samsar_score,
        "transaction_type": prop.transaction_type,
        "property_type": prop.property_type,
        "governorate": prop.governorate,
        "delegation": prop.delegation,
        "price_tnd": str(prop.price_tnd) if prop.price_tnd is not None else None,
        "initial_price_tnd": (
            str(prop.initial_price_tnd) if prop.initial_price_tnd is not None else None
        ),
        "last_price_drop_tnd": (
            str(prop.last_price_drop_tnd) if prop.last_price_drop_tnd is not None else None
        ),
        "price_per_m2": price_per_m2,
        "surface_m2": str(prop.surface_m2) if prop.surface_m2 is not None else None,
        "rooms_code": prop.rooms_code,
        "contact_phone_e164": prop.contact_phone_e164,
        "contact_handle": prop.contact_handle,
        "contact_mode": prop.contact_mode,
        "no_agencies_declared": prop.no_agencies_declared,
        "title": prop.primary_title,
        "description": prop.primary_description,
        "primary_source_url": prop.primary_source_url,
        "sources_seen": prop.sources_seen,
        "source_listings_count": prop.source_listings_count,
        "status": prop.status,
        "quarantine_reason": prop.quarantine_reason,
        "attributes": prop.attributes,
        "lifecycle_events": lifecycle_events if lifecycle_events is not None else [],
        "thumbnail_url": thumbnail_url,
        "source_published_at": (
            prop.source_published_at.isoformat() if prop.source_published_at is not None else None
        ),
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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_allow_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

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

    def _ingest_social_clip(session: Session, req: SocialClipIntakeRequest) -> dict[str, Any]:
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

    @app.post("/api/v1/intake/social-clip")
    def intake_social_clip(
        req: SocialClipIntakeRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        return _ingest_social_clip(session, req)

    @app.post("/api/v1/intake/social-clip/bulk")
    def intake_social_clip_bulk(
        req: BulkSocialClipIntakeRequest,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        published = 0
        suppressed_pro = 0
        suppressed_dnc = 0
        quarantined = 0
        merged_cross_portal = 0

        for clip in req.clips:
            item = _ingest_social_clip(session, clip)
            items.append(item)
            status = item["lead"]["status"]
            if status == "PUBLISHED":
                published += 1
            elif status == "SUPPRESSED_PRO":
                suppressed_pro += 1
            elif status == "SUPPRESSED_DNC":
                suppressed_dnc += 1
            elif status == "QUARANTINED":
                quarantined += 1
            if item["merged_cross_portal"]:
                merged_cross_portal += 1

        return {
            "total": len(items),
            "published": published,
            "suppressed_pro_or_samsar": suppressed_pro,
            "suppressed_dnc": suppressed_dnc,
            "quarantined": quarantined,
            "merged_cross_portal": merged_cross_portal,
            "items": items,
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
        q: str | None = None,
        governorate: str | None = None,
        delegation: str | None = None,
        transaction_type: list[str] | None = Query(default=None),
        property_type: list[str] | None = Query(default=None),
        rooms_code: list[str] | None = Query(default=None),
        min_price: Decimal | None = Query(default=None, ge=0),
        max_price: Decimal | None = Query(default=None, ge=0),
        min_surface: Decimal | None = Query(default=None, ge=0),
        max_surface: Decimal | None = Query(default=None, ge=0),
        source: list[str] | None = Query(default=None),
        contact_mode: list[str] | None = Query(default=None),
        event_type: list[str] | None = Query(default=None),
        feature: list[str] | None = Query(default=None),
        has_price_drop: bool = False,
        multi_portal_only: bool = False,
        exclude_no_agencies_declared: bool = False,
        max_samsar_score: float | None = Query(default=None, ge=0.0, le=1.0),
        first_seen_after: datetime | None = None,
        first_seen_before: datetime | None = None,
        sort: SortOption = "newest",
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        dialect_name = session.get_bind().dialect.name
        filters: list[Any] = [
            CanonicalProperty.status == "PUBLISHED",
            Advertiser.classification == "PARTICULIER",
        ]

        if q and q.strip():
            term = q.strip()
            pattern = f"%{term}%"
            filters.append(
                or_(
                    CanonicalProperty.primary_title.ilike(pattern),
                    CanonicalProperty.primary_description.ilike(pattern),
                    CanonicalProperty.delegation.ilike(pattern),
                    CanonicalProperty.governorate.ilike(pattern),
                )
            )
        if governorate and governorate.strip():
            norm_gov = normalize_governorate(governorate) or governorate.strip()
            filters.append(func.lower(CanonicalProperty.governorate) == norm_gov.lower())
        if delegation and delegation.strip():
            filters.append(func.lower(CanonicalProperty.delegation) == delegation.strip().lower())

        tx_types = _parse_multi_param(transaction_type)
        if tx_types:
            filters.append(CanonicalProperty.transaction_type.in_(tx_types))

        prop_types = _parse_multi_param(property_type)
        if prop_types:
            filters.append(CanonicalProperty.property_type.in_(prop_types))

        rooms = [_normalize_rooms_code(r) for r in _parse_multi_param(rooms_code)]
        if rooms:
            filters.append(CanonicalProperty.rooms_code.in_(rooms))

        if min_price is not None:
            filters.append(CanonicalProperty.price_tnd >= min_price)
        if max_price is not None:
            filters.append(CanonicalProperty.price_tnd <= max_price)
        if min_surface is not None:
            filters.append(CanonicalProperty.surface_m2 >= min_surface)
        if max_surface is not None:
            filters.append(CanonicalProperty.surface_m2 <= max_surface)

        sources = _parse_multi_param(source)
        if sources:
            src_subq = select(SourceListing.canonical_property_id).where(
                SourceListing.source.in_(sources)
            )
            filters.append(CanonicalProperty.id.in_(src_subq))

        contact_modes = _parse_multi_param(contact_mode)
        if contact_modes:
            filters.append(CanonicalProperty.contact_mode.in_(contact_modes))

        events = _parse_multi_param(event_type)
        if events:
            event_subq = select(PropertyLifecycleEvent.canonical_property_id).where(
                PropertyLifecycleEvent.event_type.in_(events)
            )
            filters.append(CanonicalProperty.id.in_(event_subq))

        features = [f.lower() for f in _parse_multi_param(feature)]
        for feat in features:
            if feat not in ALLOWED_FEATURE_FILTERS:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unsupported feature filter: {feat}",
                )
            filters.append(_build_feature_clause(feat, dialect_name))

        if has_price_drop:
            filters.append(CanonicalProperty.last_price_drop_tnd.is_not(None))
            filters.append(CanonicalProperty.last_price_drop_tnd > 0)
        if multi_portal_only:
            filters.append(CanonicalProperty.source_listings_count > 1)
        if exclude_no_agencies_declared:
            filters.append(CanonicalProperty.no_agencies_declared.is_(False))
        if max_samsar_score is not None:
            filters.append(Advertiser.samsar_score <= max_samsar_score)
        if first_seen_after is not None:
            filters.append(
                CanonicalProperty.first_seen_at
                >= _normalize_dt_for_dialect(first_seen_after, dialect_name)
            )
        if first_seen_before is not None:
            filters.append(
                CanonicalProperty.first_seen_at
                <= _normalize_dt_for_dialect(first_seen_before, dialect_name)
            )

        total = int(
            session.scalar(
                select(func.count(CanonicalProperty.id))
                .select_from(CanonicalProperty)
                .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
                .where(*filters)
            )
            or 0
        )

        order_map: dict[SortOption, tuple[Any, ...]] = {
            "newest": (
                CanonicalProperty.last_seen_at.desc(),
                CanonicalProperty.first_seen_at.desc(),
            ),
            "oldest": (CanonicalProperty.first_seen_at.asc(),),
            "price_asc": (
                CanonicalProperty.price_tnd.asc().nulls_last(),
                CanonicalProperty.last_seen_at.desc(),
            ),
            "price_desc": (
                CanonicalProperty.price_tnd.desc().nulls_last(),
                CanonicalProperty.last_seen_at.desc(),
            ),
            "surface_desc": (
                CanonicalProperty.surface_m2.desc().nulls_last(),
                CanonicalProperty.last_seen_at.desc(),
            ),
            "surface_asc": (
                CanonicalProperty.surface_m2.asc().nulls_last(),
                CanonicalProperty.last_seen_at.desc(),
            ),
            "price_drop_desc": (
                CanonicalProperty.last_price_drop_tnd.desc().nulls_last(),
                CanonicalProperty.last_seen_at.desc(),
            ),
            "samsar_score_asc": (
                Advertiser.samsar_score.asc(),
                CanonicalProperty.last_seen_at.desc(),
            ),
        }

        rows = session.execute(
            select(CanonicalProperty, Advertiser)
            .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
            .where(*filters)
            .order_by(*order_map[sort])
            .offset(offset)
            .limit(limit)
        ).all()

        prop_ids = [prop.id for prop, _ in rows]
        events_by_prop: dict[uuid.UUID, list[str]] = defaultdict(list)
        thumb_by_prop: dict[uuid.UUID, str] = {}
        if prop_ids:
            event_rows = session.execute(
                select(
                    PropertyLifecycleEvent.canonical_property_id,
                    PropertyLifecycleEvent.event_type,
                )
                .where(PropertyLifecycleEvent.canonical_property_id.in_(prop_ids))
                .distinct()
            ).all()
            for pid, ev_type in event_rows:
                events_by_prop[pid].append(ev_type)
            for pid in events_by_prop:
                events_by_prop[pid].sort()

            photo_rows = session.execute(
                select(PropertyPhoto.canonical_property_id, PropertyPhoto.image_url).where(
                    PropertyPhoto.canonical_property_id.in_(prop_ids),
                    PropertyPhoto.image_url.is_not(None),
                )
            ).all()
            for pid, img_url in photo_rows:
                if img_url and pid not in thumb_by_prop:
                    thumb_by_prop[pid] = img_url

        return {
            "total": total,
            "count": len(rows),
            "limit": limit,
            "offset": offset,
            "items": [
                _serialize_property(
                    prop,
                    adv,
                    lifecycle_events=events_by_prop.get(prop.id, []),
                    thumbnail_url=thumb_by_prop.get(prop.id),
                )
                for prop, adv in rows
            ],
        }

    @app.get("/api/v1/leads/facets")
    def get_leads_facets(session: Session = Depends(get_session)) -> dict[str, Any]:
        published_filter = (
            CanonicalProperty.status == "PUBLISHED",
            Advertiser.classification == "PARTICULIER",
        )
        rows = (
            session.execute(
                select(CanonicalProperty)
                .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
                .where(*published_filter)
            )
            .scalars()
            .all()
        )

        gov_counts: dict[str, int] = defaultdict(int)
        gov_deleg_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        tx_counts: dict[str, int] = defaultdict(int)
        type_counts: dict[str, int] = defaultdict(int)
        room_counts: dict[str, int] = defaultdict(int)
        contact_counts: dict[str, int] = defaultdict(int)
        feature_counts: dict[str, int] = dict.fromkeys(sorted(ALLOWED_FEATURE_FILTERS), 0)
        prices: list[Decimal] = []
        surfaces: list[Decimal] = []

        for prop in rows:
            if prop.governorate:
                gov_counts[prop.governorate] += 1
                if prop.delegation:
                    gov_deleg_counts[prop.governorate][prop.delegation] += 1
            tx_counts[prop.transaction_type] += 1
            type_counts[prop.property_type] += 1
            if prop.rooms_code:
                room_counts[prop.rooms_code] += 1
            contact_counts[prop.contact_mode] += 1
            attrs = prop.attributes or {}
            for feat in ALLOWED_FEATURE_FILTERS:
                if attrs.get(feat) is True:
                    feature_counts[feat] += 1
            if prop.price_tnd is not None:
                prices.append(prop.price_tnd)
            if prop.surface_m2 is not None:
                surfaces.append(prop.surface_m2)

        source_rows = session.execute(
            select(
                SourceListing.source,
                func.count(func.distinct(SourceListing.canonical_property_id)),
            )
            .join(CanonicalProperty, CanonicalProperty.id == SourceListing.canonical_property_id)
            .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
            .where(*published_filter)
            .group_by(SourceListing.source)
        ).all()
        sources = sorted(
            [{"value": src, "count": int(cnt)} for src, cnt in source_rows],
            key=lambda x: (-x["count"], x["value"]),
        )

        event_rows = session.execute(
            select(
                PropertyLifecycleEvent.event_type,
                func.count(func.distinct(PropertyLifecycleEvent.canonical_property_id)),
            )
            .join(
                CanonicalProperty,
                CanonicalProperty.id == PropertyLifecycleEvent.canonical_property_id,
            )
            .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
            .where(*published_filter)
            .group_by(PropertyLifecycleEvent.event_type)
        ).all()
        event_types = sorted(
            [{"value": ev, "count": int(cnt)} for ev, cnt in event_rows],
            key=lambda x: (-x["count"], x["value"]),
        )

        governorates = [
            {
                "value": gov,
                "count": gov_counts[gov],
                "delegations": [
                    {"value": deleg, "count": cnt}
                    for deleg, cnt in sorted(
                        gov_deleg_counts[gov].items(),
                        key=lambda kv: (-kv[1], kv[0].lower()),
                    )
                ],
            }
            for gov in sorted(gov_counts.keys(), key=lambda g: (-gov_counts[g], g.lower()))
        ]

        def _sorted_facets(counts: dict[str, int]) -> list[dict[str, Any]]:
            return [
                {"value": key, "count": val}
                for key, val in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
            ]

        return {
            "total_published": len(rows),
            "governorates": governorates,
            "transaction_types": _sorted_facets(tx_counts),
            "property_types": _sorted_facets(type_counts),
            "rooms_codes": [
                {"value": key, "count": room_counts[key]} for key in sorted(room_counts.keys())
            ],
            "sources": sources,
            "contact_modes": _sorted_facets(contact_counts),
            "event_types": event_types,
            "features": [
                {"value": key, "count": feature_counts[key]}
                for key in sorted(ALLOWED_FEATURE_FILTERS)
            ],
            "price_range": {
                "min": str(min(prices)) if prices else None,
                "max": str(max(prices)) if prices else None,
            },
            "surface_range": {
                "min": str(min(surfaces)) if surfaces else None,
                "max": str(max(surfaces)) if surfaces else None,
            },
        }

    @app.get("/api/v1/leads/{property_id}")
    def get_lead_detail(
        property_id: uuid.UUID,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        row = session.execute(
            select(CanonicalProperty, Advertiser)
            .join(Advertiser, Advertiser.id == CanonicalProperty.advertiser_id)
            .where(
                CanonicalProperty.id == property_id,
                CanonicalProperty.status == "PUBLISHED",
                Advertiser.classification == "PARTICULIER",
            )
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="Lead not found")

        prop, adv = row
        listings = session.scalars(
            select(SourceListing)
            .where(SourceListing.canonical_property_id == prop.id)
            .order_by(SourceListing.last_fetched_at.desc())
        ).all()
        photos = session.scalars(
            select(PropertyPhoto).where(
                PropertyPhoto.canonical_property_id == prop.id,
                PropertyPhoto.image_url.is_not(None),
            )
        ).all()
        events = session.scalars(
            select(PropertyLifecycleEvent)
            .where(PropertyLifecycleEvent.canonical_property_id == prop.id)
            .order_by(PropertyLifecycleEvent.occurred_at.desc())
        ).all()

        event_types = sorted({e.event_type for e in events})
        first_thumb = next((p.image_url for p in photos if p.image_url), None)
        payload = _serialize_property(
            prop,
            adv,
            lifecycle_events=event_types,
            thumbnail_url=first_thumb,
        )
        payload["advertiser"] = {
            "id": str(adv.id),
            "display_name": adv.display_name,
            "classification": adv.classification,
            "samsar_score": adv.samsar_score,
            "classification_reasons": adv.classification_reasons,
            "distinct_properties_count": adv.distinct_properties_count,
            "distinct_delegations_count": adv.distinct_delegations_count,
            "max_portal_ad_count": adv.max_portal_ad_count,
            "crowdsourced_samsar_flags": adv.crowdsourced_samsar_flags,
            "first_seen_at": adv.first_seen_at.isoformat(),
            "last_seen_at": adv.last_seen_at.isoformat(),
        }
        payload["source_listings"] = [
            {
                "id": str(sl.id),
                "source": sl.source,
                "external_id": sl.external_id,
                "source_url": sl.source_url,
                "listed_price_tnd": (
                    str(sl.listed_price_tnd) if sl.listed_price_tnd is not None else None
                ),
                "is_active": sl.is_active,
                "source_published_at": (
                    sl.source_published_at.isoformat()
                    if sl.source_published_at is not None
                    else None
                ),
                "last_fetched_at": sl.last_fetched_at.isoformat(),
            }
            for sl in listings
        ]
        payload["photos"] = [
            {"id": str(p.id), "image_url": p.image_url} for p in photos if p.image_url
        ]
        payload["events"] = [
            {
                "id": str(ev.id),
                "event_type": ev.event_type,
                "old_price_tnd": str(ev.old_price_tnd) if ev.old_price_tnd is not None else None,
                "new_price_tnd": str(ev.new_price_tnd) if ev.new_price_tnd is not None else None,
                "details": ev.details,
                "occurred_at": ev.occurred_at.isoformat(),
            }
            for ev in events
        ]
        return payload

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

    @app.post("/api/v1/sources/{source}/seed-poll")
    def api_seed_portal_poll(
        source: str,
        req: SeedPollRequest | None = None,
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        from realescrape.adapters.registry import ALL_PORTAL_SOURCES
        from realescrape.worker.portal_poller import seed_portal_index_poll

        if source not in ALL_PORTAL_SOURCES:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported portal source: {source!r}",
            )
        body = req or SeedPollRequest()
        job = seed_portal_index_poll(
            session,
            source,
            poll_id=body.poll_id,
            max_pages=body.max_pages,
            max_detail_jobs=body.max_detail_jobs,
            ignore_watermark=body.ignore_watermark,
        )
        return {
            "source": source,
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
