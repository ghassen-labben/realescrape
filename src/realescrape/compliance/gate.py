from __future__ import annotations

from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from realescrape.db.models import Advertiser, CanonicalProperty, DNCSuppression


def is_dnc_suppressed(
    session: Session,
    *,
    phone_e164: str | None,
    platform_handle: str | None,
) -> bool:
    clauses = []
    if phone_e164:
        clauses.append(
            (DNCSuppression.identity_type == "PHONE_E164")
            & (DNCSuppression.identity_value == phone_e164)
        )
    if platform_handle:
        clauses.append(
            (DNCSuppression.identity_type == "PLATFORM_HANDLE")
            & (DNCSuppression.identity_value == platform_handle)
        )
    if not clauses:
        return False
    return session.scalar(select(DNCSuppression.id).where(or_(*clauses)).limit(1)) is not None


def register_dnc_suppression(
    session: Session,
    *,
    identity_type: str,
    identity_value: str,
    reason: str = "INPDP opt-out",
) -> tuple[DNCSuppression, int]:
    existing = session.scalar(
        select(DNCSuppression).where(
            DNCSuppression.identity_type == identity_type,
            DNCSuppression.identity_value == identity_value,
        )
    )
    if existing is None:
        existing = DNCSuppression(
            identity_type=identity_type,
            identity_value=identity_value,
            reason=reason,
        )
        session.add(existing)
        session.flush()

    if identity_type == "PHONE_E164":
        props = session.scalars(
            select(CanonicalProperty).where(CanonicalProperty.contact_phone_e164 == identity_value)
        ).all()
    else:
        props = session.scalars(
            select(CanonicalProperty).where(CanonicalProperty.contact_handle == identity_value)
        ).all()

    suppressed_count = 0
    for prop in props:
        if prop.status != "SUPPRESSED_DNC":
            prop.status = "SUPPRESSED_DNC"
            prop.quarantine_reason = reason
            suppressed_count += 1
    session.flush()
    return existing, suppressed_count


def _check_outlier_reason(prop: CanonicalProperty) -> str | None:
    if not prop.governorate:
        return "missing_governorate"
    if not (prop.contact_phone_e164 or prop.contact_handle or prop.primary_source_url):
        return "missing_contact_and_source_url"
    if prop.price_tnd is not None:
        if prop.price_tnd <= Decimal("0"):
            return "non_positive_price"
        if (
            prop.transaction_type == "SALE"
            and prop.property_type in {"APARTMENT", "VILLA_HOUSE"}
            and prop.price_tnd < Decimal("10000")
        ):
            return f"sale_price_outlier_low:{prop.price_tnd}"
        if prop.transaction_type == "RENT" and prop.price_tnd > Decimal("100000"):
            return f"rent_price_outlier_high:{prop.price_tnd}"
    if (
        prop.surface_m2 is not None
        and prop.property_type in {"APARTMENT", "OFFICE"}
        and (prop.surface_m2 < Decimal("12") or prop.surface_m2 > Decimal("5000"))
    ):
        return f"surface_outlier:{prop.surface_m2}"
    return None


def apply_publish_gate(
    session: Session,
    prop: CanonicalProperty,
    advertiser: Advertiser,
) -> CanonicalProperty:
    if prop.status == "ARCHIVED_REMOVED":
        return prop

    if is_dnc_suppressed(
        session,
        phone_e164=prop.contact_phone_e164,
        platform_handle=prop.contact_handle,
    ):
        prop.status = "SUPPRESSED_DNC"
        prop.quarantine_reason = "INPDP global Do-Not-Contact suppression"
        session.flush()
        return prop

    if advertiser.classification == "PRO_OR_SAMSAR":
        prop.status = "SUPPRESSED_PRO"
        prop.quarantine_reason = None
        session.flush()
        return prop

    outlier = _check_outlier_reason(prop)
    if outlier is not None:
        prop.status = "QUARANTINED"
        prop.quarantine_reason = outlier
    else:
        prop.status = "PUBLISHED"
        prop.quarantine_reason = None

    session.flush()
    return prop
