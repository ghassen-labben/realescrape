from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB as PG_JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONBType = JSON().with_variant(PG_JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class SourceState(Base):
    __tablename__ = "source_states"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    paused_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    min_interval_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=1500)
    next_allowed_fetch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    latest_watermark_external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    latest_watermark_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    throttle_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class CrawlJob(Base):
    __tablename__ = "crawl_jobs"
    __table_args__ = (
        Index("idx_crawl_jobs_ready_lookup", "status", "next_eligible_at", "priority"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    target_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="READY")
    next_eligible_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    leased_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_meta: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class RawArtifact(Base):
    __tablename__ = "raw_artifacts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("crawl_jobs.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    requested_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    fetch_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    compression: Mapped[str] = mapped_column(String(16), nullable=False, default="zstd")
    compressed_body: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    uncompressed_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    body_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class LLMExtractionCache(Base):
    __tablename__ = "llm_extraction_cache"

    text_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    extractor_version: Mapped[str] = mapped_column(String(32), nullable=False)
    extracted_payload: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Advertiser(Base):
    __tablename__ = "advertisers"
    __table_args__ = (
        CheckConstraint(
            "classification IN ('PARTICULIER', 'PRO_OR_SAMSAR')",
            name="ck_advertisers_classification",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    classification: Mapped[str] = mapped_column(String(24), nullable=False, default="PARTICULIER")
    samsar_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    classification_reasons: Mapped[list[str]] = mapped_column(
        JSONBType, nullable=False, default=list
    )
    display_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    distinct_properties_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    distinct_delegations_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_portal_ad_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    crowdsourced_samsar_flags: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    identities: Mapped[list[AdvertiserIdentity]] = relationship(
        back_populates="advertiser", cascade="all, delete-orphan"
    )
    properties: Mapped[list[CanonicalProperty]] = relationship(back_populates="advertiser")


class AdvertiserIdentity(Base):
    __tablename__ = "advertiser_identities"
    __table_args__ = (
        UniqueConstraint("identity_type", "identity_value", name="uq_advertiser_identity"),
        CheckConstraint(
            "identity_type IN ('PHONE_E164', 'PLATFORM_HANDLE')",
            name="ck_advertiser_identity_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    advertiser_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("advertisers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    identity_type: Mapped[str] = mapped_column(String(24), nullable=False)
    identity_value: Mapped[str] = mapped_column(String(256), nullable=False)

    advertiser: Mapped[Advertiser] = relationship(back_populates="identities")


class CanonicalProperty(Base):
    __tablename__ = "canonical_properties"
    __table_args__ = (
        CheckConstraint(
            "transaction_type IN ('SALE', 'RENT', 'SHORT_RENT')",
            name="ck_canonical_properties_tx",
        ),
        CheckConstraint(
            "property_type IN ('APARTMENT', 'VILLA_HOUSE', 'LAND_FARM', "
            "'OFFICE', 'COMMERCIAL', 'OTHER')",
            name="ck_canonical_properties_type",
        ),
        CheckConstraint(
            "contact_mode IN ('PHONE', 'INBOX_ONLY', 'SOURCE_URL_FALLBACK')",
            name="ck_canonical_properties_contact_mode",
        ),
        CheckConstraint(
            "status IN ('PUBLISHED', 'SUPPRESSED_PRO', 'SUPPRESSED_DNC', "
            "'QUARANTINED', 'ARCHIVED_REMOVED')",
            name="ck_canonical_properties_status",
        ),
        Index(
            "idx_canonical_properties_attributes_gin",
            "attributes",
            postgresql_using="gin",
        ),
        Index(
            "idx_canonical_properties_search",
            "status",
            "transaction_type",
            "governorate",
            "property_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    advertiser_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("advertisers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    transaction_type: Mapped[str] = mapped_column(String(24), nullable=False)
    property_type: Mapped[str] = mapped_column(String(24), nullable=False)
    governorate: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delegation: Mapped[str | None] = mapped_column(String(128), nullable=True)
    price_tnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    initial_price_tnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    last_price_drop_tnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    surface_m2: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    rooms_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    contact_phone_e164: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    contact_handle: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    contact_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="SOURCE_URL_FALLBACK"
    )
    no_agencies_declared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    primary_title: Mapped[str] = mapped_column(Text, nullable=False)
    primary_description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    primary_source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources_seen: Mapped[list[str]] = mapped_column(JSONBType, nullable=False, default=list)
    source_listings_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUARANTINED")
    quarantine_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    raw_extracted: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    source_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    advertiser: Mapped[Advertiser] = relationship(back_populates="properties")
    source_listings: Mapped[list[SourceListing]] = relationship(back_populates="canonical_property")
    photos: Mapped[list[PropertyPhoto]] = relationship(back_populates="canonical_property")
    lifecycle_events: Mapped[list[PropertyLifecycleEvent]] = relationship(
        back_populates="canonical_property"
    )


class SourceListing(Base):
    __tablename__ = "source_listings"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_source_external_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    canonical_property_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("canonical_properties.id", ondelete="CASCADE"), nullable=False, index=True
    )
    advertiser_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("advertisers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    latest_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("raw_artifacts.id", ondelete="SET NULL"), nullable=True
    )
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    adapter_version: Mapped[str] = mapped_column(String(32), nullable=False)
    canonical_field_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    listed_price_tnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    canonical_property: Mapped[CanonicalProperty] = relationship(back_populates="source_listings")


class PropertyPhoto(Base):
    __tablename__ = "property_photos"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    canonical_property_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("canonical_properties.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_listing_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("source_listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    phash_int: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)

    canonical_property: Mapped[CanonicalProperty] = relationship(back_populates="photos")


class PropertyLifecycleEvent(Base):
    __tablename__ = "property_lifecycle_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('NEW_OWNER_LEAD', 'PRICE_DROP', 'RELISTED', 'STALE_UNSOLD', 'REMOVED')",
            name="ck_lifecycle_event_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    canonical_property_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("canonical_properties.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    old_price_tnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    new_price_tnd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONBType, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    canonical_property: Mapped[CanonicalProperty] = relationship(back_populates="lifecycle_events")


class DNCSuppression(Base):
    __tablename__ = "dnc_suppressions"
    __table_args__ = (
        UniqueConstraint("identity_type", "identity_value", name="uq_dnc_identity"),
        CheckConstraint(
            "identity_type IN ('PHONE_E164', 'PLATFORM_HANDLE')",
            name="ck_dnc_identity_type",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    identity_type: Mapped[str] = mapped_column(String(24), nullable=False)
    identity_value: Mapped[str] = mapped_column(String(256), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="INPDP opt-out")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class AgencySamsarFlag(Base):
    __tablename__ = "agency_samsar_flags"
    __table_args__ = (UniqueConstraint("advertiser_id", "agency_id", name="uq_agency_samsar_flag"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    advertiser_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("advertisers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agency_id: Mapped[str] = mapped_column(String(128), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
