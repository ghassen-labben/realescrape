"""Initial V1 schema: frontier, compressed artifacts, advertiser ledger, canonical properties, compliance.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

jsonb_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "source_states",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("paused_reason", sa.Text(), nullable=True),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("min_interval_ms", sa.Integer(), nullable=False, server_default="1500"),
        sa.Column("next_allowed_fetch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latest_watermark_external_id", sa.String(128), nullable=True),
        sa.Column("latest_watermark_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("throttle_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "crawl_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("job_type", sa.String(32), nullable=False),
        sa.Column("dedup_key", sa.String(256), nullable=False, unique=True),
        sa.Column("target_url", sa.Text(), nullable=True),
        sa.Column("external_id", sa.String(128), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("status", sa.String(24), nullable=False, server_default="READY"),
        sa.Column("next_eligible_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("leased_by", sa.String(128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("payload_meta", jsonb_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_crawl_jobs_source", "crawl_jobs", ["source"])
    op.create_index(
        "idx_crawl_jobs_ready_lookup",
        "crawl_jobs",
        ["status", "next_eligible_at", "priority"],
    )

    op.create_table(
        "raw_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "job_id",
            sa.Uuid(),
            sa.ForeignKey("crawl_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("job_type", sa.String(32), nullable=False),
        sa.Column("requested_url", sa.Text(), nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("fetch_mode", sa.String(32), nullable=False),
        sa.Column("compression", sa.String(16), nullable=False, server_default="zstd"),
        sa.Column("compressed_body", sa.LargeBinary(), nullable=False),
        sa.Column("uncompressed_bytes", sa.Integer(), nullable=False),
        sa.Column("body_sha256", sa.String(64), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_raw_artifacts_source", "raw_artifacts", ["source"])
    op.create_index("ix_raw_artifacts_body_sha256", "raw_artifacts", ["body_sha256"])
    op.create_index("ix_raw_artifacts_expires_at", "raw_artifacts", ["expires_at"])

    op.create_table(
        "llm_extraction_cache",
        sa.Column("text_sha256", sa.String(64), primary_key=True),
        sa.Column("extractor_version", sa.String(32), nullable=False),
        sa.Column("extracted_payload", jsonb_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "advertisers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("classification", sa.String(24), nullable=False, server_default="PARTICULIER"),
        sa.Column("samsar_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("classification_reasons", jsonb_type, nullable=False),
        sa.Column("display_name", sa.String(256), nullable=True),
        sa.Column("distinct_properties_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("distinct_delegations_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_portal_ad_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("crowdsourced_samsar_flags", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "classification IN ('PARTICULIER', 'PRO_OR_SAMSAR')",
            name="ck_advertisers_classification",
        ),
    )

    op.create_table(
        "advertiser_identities",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "advertiser_id",
            sa.Uuid(),
            sa.ForeignKey("advertisers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("identity_type", sa.String(24), nullable=False),
        sa.Column("identity_value", sa.String(256), nullable=False),
        sa.UniqueConstraint("identity_type", "identity_value", name="uq_advertiser_identity"),
        sa.CheckConstraint(
            "identity_type IN ('PHONE_E164', 'PLATFORM_HANDLE')",
            name="ck_advertiser_identity_type",
        ),
    )
    op.create_index(
        "ix_advertiser_identities_advertiser_id", "advertiser_identities", ["advertiser_id"]
    )

    op.create_table(
        "canonical_properties",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "advertiser_id",
            sa.Uuid(),
            sa.ForeignKey("advertisers.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("transaction_type", sa.String(24), nullable=False),
        sa.Column("property_type", sa.String(24), nullable=False),
        sa.Column("governorate", sa.String(64), nullable=True),
        sa.Column("delegation", sa.String(128), nullable=True),
        sa.Column("price_tnd", sa.Numeric(14, 2), nullable=True),
        sa.Column("initial_price_tnd", sa.Numeric(14, 2), nullable=True),
        sa.Column("last_price_drop_tnd", sa.Numeric(14, 2), nullable=True),
        sa.Column("surface_m2", sa.Numeric(10, 2), nullable=True),
        sa.Column("rooms_code", sa.String(16), nullable=True),
        sa.Column("contact_phone_e164", sa.String(32), nullable=True),
        sa.Column("contact_handle", sa.String(256), nullable=True),
        sa.Column(
            "contact_mode",
            sa.String(32),
            nullable=False,
            server_default="SOURCE_URL_FALLBACK",
        ),
        sa.Column("no_agencies_declared", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("primary_title", sa.Text(), nullable=False),
        sa.Column("primary_description", sa.Text(), nullable=False, server_default=""),
        sa.Column("primary_source_url", sa.Text(), nullable=True),
        sa.Column("sources_seen", jsonb_type, nullable=False),
        sa.Column("source_listings_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUARANTINED"),
        sa.Column("quarantine_reason", sa.Text(), nullable=True),
        sa.Column("attributes", jsonb_type, nullable=False),
        sa.Column("raw_extracted", jsonb_type, nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "transaction_type IN ('SALE', 'RENT', 'SHORT_RENT')",
            name="ck_canonical_properties_tx",
        ),
        sa.CheckConstraint(
            "property_type IN ('APARTMENT', 'VILLA_HOUSE', 'LAND_FARM', 'OFFICE', 'COMMERCIAL', 'OTHER')",
            name="ck_canonical_properties_type",
        ),
        sa.CheckConstraint(
            "contact_mode IN ('PHONE', 'INBOX_ONLY', 'SOURCE_URL_FALLBACK')",
            name="ck_canonical_properties_contact_mode",
        ),
        sa.CheckConstraint(
            "status IN ('PUBLISHED', 'SUPPRESSED_PRO', 'SUPPRESSED_DNC', 'QUARANTINED', 'ARCHIVED_REMOVED')",
            name="ck_canonical_properties_status",
        ),
    )
    op.create_index(
        "ix_canonical_properties_advertiser_id", "canonical_properties", ["advertiser_id"]
    )
    op.create_index(
        "ix_canonical_properties_contact_phone_e164",
        "canonical_properties",
        ["contact_phone_e164"],
    )
    op.create_index(
        "ix_canonical_properties_contact_handle", "canonical_properties", ["contact_handle"]
    )
    op.create_index(
        "idx_canonical_properties_attributes_gin",
        "canonical_properties",
        ["attributes"],
        postgresql_using="gin",
    )
    op.create_index(
        "idx_canonical_properties_search",
        "canonical_properties",
        ["status", "transaction_type", "governorate", "property_type"],
    )

    op.create_table(
        "source_listings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=False),
        sa.Column(
            "canonical_property_id",
            sa.Uuid(),
            sa.ForeignKey("canonical_properties.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "advertiser_id",
            sa.Uuid(),
            sa.ForeignKey("advertisers.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "latest_artifact_id",
            sa.Uuid(),
            sa.ForeignKey("raw_artifacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("adapter_version", sa.String(32), nullable=False),
        sa.Column("canonical_field_hash", sa.String(64), nullable=False),
        sa.Column("listed_price_tnd", sa.Numeric(14, 2), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("source_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source", "external_id", name="uq_source_external_id"),
    )
    op.create_index(
        "ix_source_listings_canonical_property_id", "source_listings", ["canonical_property_id"]
    )
    op.create_index("ix_source_listings_advertiser_id", "source_listings", ["advertiser_id"])

    op.create_table(
        "property_photos",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "canonical_property_id",
            sa.Uuid(),
            sa.ForeignKey("canonical_properties.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_listing_id",
            sa.Uuid(),
            sa.ForeignKey("source_listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("phash_int", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ix_property_photos_canonical_property_id", "property_photos", ["canonical_property_id"]
    )
    op.create_index(
        "ix_property_photos_source_listing_id", "property_photos", ["source_listing_id"]
    )
    op.create_index("ix_property_photos_phash_int", "property_photos", ["phash_int"])

    op.create_table(
        "property_lifecycle_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "canonical_property_id",
            sa.Uuid(),
            sa.ForeignKey("canonical_properties.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(24), nullable=False),
        sa.Column("old_price_tnd", sa.Numeric(14, 2), nullable=True),
        sa.Column("new_price_tnd", sa.Numeric(14, 2), nullable=True),
        sa.Column("details", jsonb_type, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('NEW_OWNER_LEAD', 'PRICE_DROP', 'RELISTED', 'STALE_UNSOLD', 'REMOVED')",
            name="ck_lifecycle_event_type",
        ),
    )
    op.create_index(
        "ix_property_lifecycle_events_canonical_property_id",
        "property_lifecycle_events",
        ["canonical_property_id"],
    )
    op.create_index(
        "ix_property_lifecycle_events_event_type", "property_lifecycle_events", ["event_type"]
    )

    op.create_table(
        "dnc_suppressions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("identity_type", sa.String(24), nullable=False),
        sa.Column("identity_value", sa.String(256), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default="INPDP opt-out"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("identity_type", "identity_value", name="uq_dnc_identity"),
        sa.CheckConstraint(
            "identity_type IN ('PHONE_E164', 'PLATFORM_HANDLE')",
            name="ck_dnc_identity_type",
        ),
    )

    op.create_table(
        "agency_samsar_flags",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "advertiser_id",
            sa.Uuid(),
            sa.ForeignKey("advertisers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agency_id", sa.String(128), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("advertiser_id", "agency_id", name="uq_agency_samsar_flag"),
    )
    op.create_index(
        "ix_agency_samsar_flags_advertiser_id", "agency_samsar_flags", ["advertiser_id"]
    )


def downgrade() -> None:
    op.drop_table("agency_samsar_flags")
    op.drop_table("dnc_suppressions")
    op.drop_table("property_lifecycle_events")
    op.drop_table("property_photos")
    op.drop_table("source_listings")
    op.drop_index("idx_canonical_properties_search", table_name="canonical_properties")
    op.drop_index("idx_canonical_properties_attributes_gin", table_name="canonical_properties")
    op.drop_table("canonical_properties")
    op.drop_table("advertiser_identities")
    op.drop_table("advertisers")
    op.drop_table("llm_extraction_cache")
    op.drop_table("raw_artifacts")
    op.drop_index("idx_crawl_jobs_ready_lookup", table_name="crawl_jobs")
    op.drop_table("crawl_jobs")
    op.drop_table("source_states")
