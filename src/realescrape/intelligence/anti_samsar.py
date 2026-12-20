from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from realescrape.db.models import (
    Advertiser,
    AdvertiserIdentity,
    AgencySamsarFlag,
    CanonicalProperty,
    SourceListing,
)
from realescrape.extract.unstructured import strip_no_agencies_clauses

_AGENCY_NAME_RE = re.compile(
    r"\b(?:immo|immobilier|immobili[eè]re|agence|real\s*estate|courtage|broker|re/?max|century\s*21|tecnocasa|samsar)\b|وكالة\s*عقارية|سمسار",
    re.I,
)
_AGENCY_BOILERPLATE_RE = re.compile(
    r"\b(?:frais\s+de\s+visite|bon\s+de\s+visite|commission|notre\s+agence|l['’]agence|honoraires\s+d['’]agence|frais\s+d['’]agence|réf(?:érence)?\s*:?\s*[a-z]{2,}\d{3,})\b|وكالة\s*عقارية|معلوم\s*الزيارة|عمولة",
    re.I,
)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _merge_advertisers(session: Session, primary: Advertiser, secondary: Advertiser) -> Advertiser:
    if primary.id == secondary.id:
        return primary
    primary.max_portal_ad_count = max(primary.max_portal_ad_count, secondary.max_portal_ad_count)
    if not primary.display_name and secondary.display_name:
        primary.display_name = secondary.display_name
    primary.first_seen_at = min(_as_utc(primary.first_seen_at), _as_utc(secondary.first_seen_at))
    primary.last_seen_at = max(_as_utc(primary.last_seen_at), _as_utc(secondary.last_seen_at))

    for ident in session.scalars(
        select(AdvertiserIdentity).where(AdvertiserIdentity.advertiser_id == secondary.id)
    ).all():
        ident.advertiser_id = primary.id

    for prop in session.scalars(
        select(CanonicalProperty).where(CanonicalProperty.advertiser_id == secondary.id)
    ).all():
        prop.advertiser_id = primary.id

    for sl in session.scalars(
        select(SourceListing).where(SourceListing.advertiser_id == secondary.id)
    ).all():
        sl.advertiser_id = primary.id

    primary_agencies = set(
        session.scalars(
            select(AgencySamsarFlag.agency_id).where(AgencySamsarFlag.advertiser_id == primary.id)
        ).all()
    )
    for flag in session.scalars(
        select(AgencySamsarFlag).where(AgencySamsarFlag.advertiser_id == secondary.id)
    ).all():
        if flag.agency_id in primary_agencies:
            session.delete(flag)
        else:
            flag.advertiser_id = primary.id

    session.flush()
    session.delete(secondary)
    session.flush()
    return primary


def resolve_or_create_advertiser(
    session: Session,
    *,
    phone_e164: str | None,
    platform_handle: str | None,
    display_name: str | None,
    portal_ad_count: int = 0,
    seen_at: datetime | None = None,
) -> Advertiser:
    now = _as_utc(seen_at) if seen_at is not None else datetime.now(UTC)
    lookup_pairs: list[tuple[str, str]] = []
    if phone_e164:
        lookup_pairs.append(("PHONE_E164", phone_e164))
    if platform_handle:
        lookup_pairs.append(("PLATFORM_HANDLE", platform_handle))

    found: dict[uuid.UUID, Advertiser] = {}
    for id_type, id_val in lookup_pairs:
        ident = session.scalar(
            select(AdvertiserIdentity).where(
                AdvertiserIdentity.identity_type == id_type,
                AdvertiserIdentity.identity_value == id_val,
            )
        )
        if ident is not None:
            adv = session.get(Advertiser, ident.advertiser_id)
            if adv is not None:
                found[adv.id] = adv

    if not found:
        advertiser = Advertiser(
            classification="PARTICULIER",
            samsar_score=0.0,
            classification_reasons=[],
            display_name=display_name,
            max_portal_ad_count=portal_ad_count,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(advertiser)
        session.flush()
    else:
        ordered = sorted(found.values(), key=lambda a: _as_utc(a.first_seen_at))
        advertiser = ordered[0]
        for other in ordered[1:]:
            advertiser = _merge_advertisers(session, advertiser, other)
        if display_name and not advertiser.display_name:
            advertiser.display_name = display_name
        advertiser.max_portal_ad_count = max(advertiser.max_portal_ad_count, portal_ad_count)
        advertiser.last_seen_at = max(_as_utc(advertiser.last_seen_at), now)

    existing_keys = {
        (row[0], row[1])
        for row in session.execute(
            select(AdvertiserIdentity.identity_type, AdvertiserIdentity.identity_value).where(
                AdvertiserIdentity.advertiser_id == advertiser.id
            )
        ).all()
    }
    for id_type, id_val in lookup_pairs:
        if (id_type, id_val) not in existing_keys:
            session.add(
                AdvertiserIdentity(
                    advertiser_id=advertiser.id,
                    identity_type=id_type,
                    identity_value=id_val,
                )
            )
            existing_keys.add((id_type, id_val))
    session.flush()
    return advertiser


def evaluate_and_update_advertiser(
    session: Session,
    advertiser: Advertiser,
    *,
    is_shop: bool = False,
    portal_ad_count: int = 0,
    threshold: float = 0.60,
) -> Advertiser:
    props = session.scalars(
        select(CanonicalProperty).where(CanonicalProperty.advertiser_id == advertiser.id)
    ).all()
    delegations = {
        (p.governorate or "", p.delegation.strip().lower())
        for p in props
        if p.delegation and p.delegation.strip()
    }
    flags_count = len(
        session.scalars(
            select(AgencySamsarFlag.id).where(AgencySamsarFlag.advertiser_id == advertiser.id)
        ).all()
    )

    advertiser.distinct_properties_count = len(props)
    advertiser.distinct_delegations_count = len(delegations)
    advertiser.max_portal_ad_count = max(advertiser.max_portal_ad_count, portal_ad_count)
    advertiser.crowdsourced_samsar_flags = flags_count

    score = 0.0
    reasons: list[str] = []

    if is_shop or "portal_is_shop" in (advertiser.classification_reasons or []):
        score += 0.95
        reasons.append("portal_is_shop")

    if advertiser.max_portal_ad_count >= 10:
        score += 0.70
        reasons.append(f"high_portal_ad_count:{advertiser.max_portal_ad_count}")
    elif advertiser.max_portal_ad_count >= 5:
        score += 0.45
        reasons.append(f"elevated_portal_ad_count:{advertiser.max_portal_ad_count}")

    handles = list(
        session.scalars(
            select(AdvertiserIdentity.identity_value).where(
                AdvertiserIdentity.advertiser_id == advertiser.id,
                AdvertiserIdentity.identity_type == "PLATFORM_HANDLE",
            )
        ).all()
    )
    if advertiser.display_name and _AGENCY_NAME_RE.search(advertiser.display_name):
        score += 0.45
        reasons.append("agency_display_name")
    elif any(_AGENCY_NAME_RE.search(h) for h in handles):
        score += 0.45
        reasons.append("agency_handle")

    boilerplate_hit = False
    any_no_agencies = False
    for prop in props:
        if prop.no_agencies_declared:
            any_no_agencies = True
        sanitized = strip_no_agencies_clauses(f"{prop.primary_title}\n{prop.primary_description}")
        if _AGENCY_BOILERPLATE_RE.search(sanitized):
            boilerplate_hit = True
    if boilerplate_hit:
        score += 0.50
        reasons.append("agency_boilerplate")

    if advertiser.distinct_properties_count >= 4:
        score += 0.65
        reasons.append(f"multi_property_velocity:{advertiser.distinct_properties_count}")
    elif advertiser.distinct_properties_count >= 3 and advertiser.distinct_delegations_count >= 2:
        score += 0.65
        reasons.append(
            f"multi_delegation_velocity:{advertiser.distinct_properties_count}/{advertiser.distinct_delegations_count}"
        )
    elif advertiser.distinct_properties_count >= 2 and advertiser.distinct_delegations_count >= 2:
        score += 0.30
        reasons.append("cross_delegation_repeat")

    if flags_count >= 2:
        score += 0.65
        reasons.append(f"crowdsourced_flags:{flags_count}")
    elif flags_count == 1:
        score += 0.35
        reasons.append("crowdsourced_flags:1")

    if any_no_agencies and not is_shop:
        score -= 0.35
        reasons.append("owner_no_agencies_declared")

    score = max(0.0, min(1.0, round(score, 3)))
    advertiser.samsar_score = score
    advertiser.classification_reasons = reasons
    advertiser.classification = "PRO_OR_SAMSAR" if score >= threshold else "PARTICULIER"

    if advertiser.classification == "PRO_OR_SAMSAR":
        for prop in props:
            if prop.status == "PUBLISHED":
                prop.status = "SUPPRESSED_PRO"
                prop.quarantine_reason = None

    session.flush()
    return advertiser


def record_samsar_flag(
    session: Session,
    *,
    advertiser_id: uuid.UUID,
    agency_id: str,
    notes: str | None = None,
    threshold: float = 0.60,
) -> Advertiser:
    advertiser = session.get(Advertiser, advertiser_id)
    if advertiser is None:
        raise ValueError(f"Advertiser not found: {advertiser_id}")

    existing = session.scalar(
        select(AgencySamsarFlag).where(
            AgencySamsarFlag.advertiser_id == advertiser_id,
            AgencySamsarFlag.agency_id == agency_id,
        )
    )
    if existing is None:
        session.add(
            AgencySamsarFlag(
                advertiser_id=advertiser_id,
                agency_id=agency_id,
                notes=notes,
            )
        )
        session.flush()
    return evaluate_and_update_advertiser(session, advertiser, threshold=threshold)
