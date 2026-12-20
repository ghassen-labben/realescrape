from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from realescrape.db.models import (
    Advertiser,
    CanonicalProperty,
    PropertyLifecycleEvent,
    PropertyPhoto,
    SourceListing,
)
from realescrape.extract.images import hamming_distance_int64
from realescrape.normalize.normalizer import NormalizedListing


@dataclass(slots=True)
class DedupOutcome:
    canonical_property: CanonicalProperty
    source_listing: SourceListing
    events_emitted: list[str] = field(default_factory=list)
    merged_cross_portal: bool = False
    stale_skipped: bool = False


def _within_ratio(a: Decimal | None, b: Decimal | None, max_diff_ratio: Decimal) -> bool:
    if a is None or b is None:
        return True
    if a <= 0 or b <= 0:
        return True
    hi = max(a, b)
    lo = min(a, b)
    return (hi - lo) / hi <= max_diff_ratio


def _find_property_by_phash(
    session: Session,
    *,
    transaction_type: str,
    governorate: str | None,
    image_phashes: list[int],
    max_hamming: int = 5,
) -> CanonicalProperty | None:
    if not image_phashes:
        return None
    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"

    if dialect_name == "postgresql":
        gov_clause = (
            "AND (cp.governorate IS NULL OR cp.governorate = :gov)" if governorate else ""
        )
        sql = text(
            f"""
            SELECT cp.id
            FROM property_photos pp
            JOIN canonical_properties cp ON cp.id = pp.canonical_property_id
            WHERE cp.transaction_type = :tx
              {gov_clause}
              AND bit_count((pp.phash_int # :target)::bit(64)) <= :max_dist
            ORDER BY cp.first_seen_at ASC
            LIMIT 1
            """
        )
        for target in image_phashes:
            params: dict[str, object] = {
                "tx": transaction_type,
                "target": target,
                "max_dist": max_hamming,
            }
            if governorate:
                params["gov"] = governorate
            row = session.execute(sql, params).first()
            if row is not None:
                return session.get(CanonicalProperty, row[0])
        return None

    # Portable Python fallback for SQLite unit tests
    candidates = session.scalars(
        select(PropertyPhoto)
        .join(CanonicalProperty, CanonicalProperty.id == PropertyPhoto.canonical_property_id)
        .where(CanonicalProperty.transaction_type == transaction_type)
    ).all()
    for photo in candidates:
        prop = session.get(CanonicalProperty, photo.canonical_property_id)
        if prop is None:
            continue
        if governorate and prop.governorate and prop.governorate != governorate:
            continue
        if any(
            hamming_distance_int64(photo.phash_int, target) <= max_hamming
            for target in image_phashes
        ):
            return prop
    return None


def _find_matching_property(
    session: Session,
    normalized: NormalizedListing,
    advertiser: Advertiser,
) -> CanonicalProperty | None:
    # 1. Cross-portal perceptual image hash match
    by_photo = _find_property_by_phash(
        session,
        transaction_type=normalized.transaction_type,
        governorate=normalized.governorate,
        image_phashes=normalized.image_phashes,
    )
    if by_photo is not None:
        return by_photo

    # 2. Same advertiser + transaction + property type + compatible rooms/surface/price
    candidates = session.scalars(
        select(CanonicalProperty).where(
            CanonicalProperty.advertiser_id == advertiser.id,
            CanonicalProperty.transaction_type == normalized.transaction_type,
            CanonicalProperty.property_type == normalized.property_type,
        )
    ).all()
    for prop in candidates:
        if (
            normalized.governorate
            and prop.governorate
            and normalized.governorate != prop.governorate
        ):
            continue
        if normalized.rooms_code and prop.rooms_code and normalized.rooms_code != prop.rooms_code:
            continue
        if not _within_ratio(normalized.surface_m2, prop.surface_m2, Decimal("0.12")):
            continue
        if not _within_ratio(normalized.price_tnd, prop.price_tnd, Decimal("0.20")):
            continue
        if (
            normalized.delegation
            and prop.delegation
            and normalized.delegation.lower() != prop.delegation.lower()
        ):
            continue
        return prop
    return None


def _emit_event(
    session: Session,
    *,
    canonical_property_id: uuid.UUID,
    event_type: str,
    old_price_tnd: Decimal | None = None,
    new_price_tnd: Decimal | None = None,
    details: dict | None = None,
    occurred_at: datetime | None = None,
) -> None:
    session.add(
        PropertyLifecycleEvent(
            canonical_property_id=canonical_property_id,
            event_type=event_type,
            old_price_tnd=old_price_tnd,
            new_price_tnd=new_price_tnd,
            details=details or {},
            occurred_at=occurred_at or datetime.now(UTC),
        )
    )


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def upsert_and_deduplicate(
    session: Session,
    normalized: NormalizedListing,
    advertiser: Advertiser,
    *,
    artifact_id: uuid.UUID | None = None,
) -> DedupOutcome:
    events: list[str] = []
    merged_cross_portal = False

    existing_listing = session.scalar(
        select(SourceListing).where(
            SourceListing.source == normalized.source,
            SourceListing.external_id == normalized.external_id,
        )
    )

    if existing_listing is not None:
        if _as_utc(normalized.fetched_at) < _as_utc(existing_listing.last_fetched_at):
            prop = session.get(CanonicalProperty, existing_listing.canonical_property_id)
            assert prop is not None
            return DedupOutcome(
                canonical_property=prop,
                source_listing=existing_listing,
                stale_skipped=True,
            )
        prop = session.get(CanonicalProperty, existing_listing.canonical_property_id)
        assert prop is not None
    else:
        prop = _find_matching_property(session, normalized, advertiser)
        if prop is not None:
            merged_cross_portal = normalized.source not in (prop.sources_seen or [])
        else:
            prop = CanonicalProperty(
                advertiser_id=advertiser.id,
                transaction_type=normalized.transaction_type,
                property_type=normalized.property_type,
                governorate=normalized.governorate,
                delegation=normalized.delegation,
                price_tnd=normalized.price_tnd,
                initial_price_tnd=normalized.price_tnd,
                surface_m2=normalized.surface_m2,
                rooms_code=normalized.rooms_code,
                contact_phone_e164=normalized.phone_e164,
                contact_handle=normalized.platform_handle,
                contact_mode=normalized.contact_mode,
                no_agencies_declared=normalized.no_agencies_declared,
                primary_title=normalized.title,
                primary_description=normalized.description,
                primary_source_url=normalized.source_url,
                sources_seen=[normalized.source],
                source_listings_count=1,
                status="QUARANTINED",
                attributes=dict(normalized.attributes),
                raw_extracted=dict(normalized.raw_extracted),
                first_seen_at=normalized.fetched_at,
                last_seen_at=normalized.fetched_at,
                source_published_at=normalized.published_at,
            )
            session.add(prop)
            session.flush()
            _emit_event(
                session,
                canonical_property_id=prop.id,
                event_type="NEW_OWNER_LEAD",
                new_price_tnd=normalized.price_tnd,
                details={"source": normalized.source, "external_id": normalized.external_id},
                occurred_at=normalized.fetched_at,
            )
            events.append("NEW_OWNER_LEAD")

    # Apply price drop detection & field enrichment on existing/merged property
    if "NEW_OWNER_LEAD" not in events and not normalized.is_removed:
        old_price = prop.price_tnd
        if (
            old_price is not None
            and normalized.price_tnd is not None
            and normalized.price_tnd < old_price * Decimal("0.98")
        ):
            drop_amount = (old_price - normalized.price_tnd).quantize(Decimal("0.01"))
            prop.last_price_drop_tnd = drop_amount
            prop.price_tnd = normalized.price_tnd
            _emit_event(
                session,
                canonical_property_id=prop.id,
                event_type="PRICE_DROP",
                old_price_tnd=old_price,
                new_price_tnd=normalized.price_tnd,
                details={
                    "drop_tnd": str(drop_amount),
                    "source": normalized.source,
                    "external_id": normalized.external_id,
                },
                occurred_at=normalized.fetched_at,
            )
            events.append("PRICE_DROP")
        elif prop.price_tnd is None and normalized.price_tnd is not None:
            prop.price_tnd = normalized.price_tnd
            prop.initial_price_tnd = normalized.price_tnd

        if prop.status == "ARCHIVED_REMOVED":
            prop.status = "QUARANTINED"
            _emit_event(
                session,
                canonical_property_id=prop.id,
                event_type="RELISTED",
                new_price_tnd=normalized.price_tnd,
                details={"source": normalized.source, "external_id": normalized.external_id},
                occurred_at=normalized.fetched_at,
            )
            events.append("RELISTED")

        if not prop.contact_phone_e164 and normalized.phone_e164:
            prop.contact_phone_e164 = normalized.phone_e164
            prop.contact_mode = "PHONE"
        if not prop.contact_handle and normalized.platform_handle:
            prop.contact_handle = normalized.platform_handle
        if not prop.governorate and normalized.governorate:
            prop.governorate = normalized.governorate
        if not prop.delegation and normalized.delegation:
            prop.delegation = normalized.delegation
        if not prop.surface_m2 and normalized.surface_m2:
            prop.surface_m2 = normalized.surface_m2
        if not prop.rooms_code and normalized.rooms_code:
            prop.rooms_code = normalized.rooms_code
        if normalized.no_agencies_declared:
            prop.no_agencies_declared = True
        prop.attributes = {**(prop.attributes or {}), **normalized.attributes}
        prop.raw_extracted = {**(prop.raw_extracted or {}), **normalized.raw_extracted}
        prop.last_seen_at = max(_as_utc(prop.last_seen_at), _as_utc(normalized.fetched_at))

    # Upsert SourceListing
    if existing_listing is None:
        source_listing = SourceListing(
            source=normalized.source,
            external_id=normalized.external_id,
            canonical_property_id=prop.id,
            advertiser_id=advertiser.id,
            latest_artifact_id=artifact_id,
            source_url=normalized.source_url,
            adapter_version=normalized.adapter_version,
            canonical_field_hash=normalized.canonical_field_hash,
            listed_price_tnd=normalized.price_tnd,
            is_active=not normalized.is_removed,
            source_published_at=normalized.published_at,
            last_fetched_at=normalized.fetched_at,
        )
        session.add(source_listing)
        session.flush()
    else:
        source_listing = existing_listing
        source_listing.latest_artifact_id = artifact_id or source_listing.latest_artifact_id
        source_listing.adapter_version = normalized.adapter_version
        source_listing.canonical_field_hash = normalized.canonical_field_hash
        source_listing.listed_price_tnd = normalized.price_tnd
        source_listing.is_active = not normalized.is_removed
        source_listing.last_fetched_at = normalized.fetched_at

    # Sync sources_seen and count
    all_listings = session.scalars(
        select(SourceListing).where(SourceListing.canonical_property_id == prop.id)
    ).all()
    prop.sources_seen = sorted({sl.source for sl in all_listings})
    prop.source_listings_count = len(all_listings)

    # Record distinct perceptual photo hashes
    existing_hashes = {
        p.phash_int
        for p in session.scalars(
            select(PropertyPhoto).where(PropertyPhoto.source_listing_id == source_listing.id)
        ).all()
    }
    for idx, phash in enumerate(normalized.image_phashes):
        if phash in existing_hashes:
            continue
        img_url = normalized.images[idx] if idx < len(normalized.images) else None
        session.add(
            PropertyPhoto(
                canonical_property_id=prop.id,
                source_listing_id=source_listing.id,
                image_url=img_url,
                phash_int=phash,
            )
        )
        existing_hashes.add(phash)

    if normalized.is_removed and not any(sl.is_active for sl in all_listings):
        prop.status = "ARCHIVED_REMOVED"
        _emit_event(
            session,
            canonical_property_id=prop.id,
            event_type="REMOVED",
            old_price_tnd=prop.price_tnd,
            details={"source": normalized.source, "external_id": normalized.external_id},
            occurred_at=normalized.fetched_at,
        )
        events.append("REMOVED")

    session.flush()
    return DedupOutcome(
        canonical_property=prop,
        source_listing=source_listing,
        events_emitted=events,
        merged_cross_portal=merged_cross_portal,
    )
