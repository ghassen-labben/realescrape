from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from realescrape.adapters.base import CandidateListing
from realescrape.extract.images import OCRProviderProtocol, run_ocr_if_needed
from realescrape.extract.unstructured import (
    extract_unstructured_fields,
    normalize_governorate,
    normalize_tn_phone,
)


@dataclass(slots=True)
class NormalizedListing:
    source: str
    external_id: str
    adapter_version: str
    source_url: str | None
    title: str
    description: str
    transaction_type: str
    property_type: str
    governorate: str | None
    delegation: str | None
    price_tnd: Decimal | None
    surface_m2: Decimal | None
    rooms_code: str | None
    phone_e164: str | None
    platform_handle: str | None
    seller_name: str | None
    contact_mode: str
    no_agencies_declared: bool
    is_shop: bool
    portal_ad_count: int
    is_removed: bool
    images: list[str]
    image_phashes: list[int]
    published_at: datetime | None
    fetched_at: datetime
    canonical_field_hash: str
    attributes: dict[str, Any] = field(default_factory=dict)
    raw_extracted: dict[str, Any] = field(default_factory=dict)


def _compute_field_hash(
    *,
    transaction_type: str,
    property_type: str,
    governorate: str | None,
    delegation: str | None,
    price_tnd: Decimal | None,
    surface_m2: Decimal | None,
    rooms_code: str | None,
    phone_e164: str | None,
    is_removed: bool,
) -> str:
    payload = {
        "tx": transaction_type,
        "type": property_type,
        "gov": governorate,
        "deleg": delegation,
        "price": str(price_tnd) if price_tnd is not None else None,
        "surface": str(surface_m2) if surface_m2 is not None else None,
        "rooms": rooms_code,
        "phone": phone_e164,
        "removed": is_removed,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def normalize_candidate(
    candidate: CandidateListing,
    *,
    ocr_provider: OCRProviderProtocol | None = None,
) -> NormalizedListing:
    combined_text = f"{candidate.title}\n{candidate.description}".strip()
    extracted = extract_unstructured_fields(combined_text)

    phone = normalize_tn_phone(candidate.raw_phone) or extracted.phone_e164
    ocr_text = ""
    if phone is None and candidate.image_bytes_list and ocr_provider is not None:
        ocr_text = run_ocr_if_needed(
            has_phone=False,
            image_bytes_list=candidate.image_bytes_list,
            ocr_provider=ocr_provider,
        )
        if ocr_text:
            ocr_extracted = extract_unstructured_fields(ocr_text)
            phone = ocr_extracted.phone_e164

    # Rescue dummy portal prices (e.g. 0 or 1 DT placeholders) from description text.
    price_tnd = candidate.raw_price
    if price_tnd is None or price_tnd <= Decimal("10"):
        if extracted.price_tnd is not None:
            price_tnd = extracted.price_tnd
    else:
        price_tnd = price_tnd.quantize(Decimal("0.01"))

    # Rescue dummy surface placeholders (e.g. 1 m² on Tayara) from description text.
    surface_m2 = candidate.raw_surface_m2
    if surface_m2 is None or surface_m2 <= Decimal("5"):
        if extracted.surface_m2 is not None:
            surface_m2 = extracted.surface_m2
    else:
        surface_m2 = surface_m2.quantize(Decimal("0.01"))

    tx_type = candidate.raw_transaction_type or extracted.transaction_type or "SALE"
    if tx_type not in {"SALE", "RENT", "SHORT_RENT"}:
        tx_type = extracted.transaction_type or "SALE"

    prop_type = candidate.raw_property_type or extracted.property_type or "OTHER"
    if prop_type not in {"APARTMENT", "VILLA_HOUSE", "LAND_FARM", "OFFICE", "COMMERCIAL", "OTHER"}:
        prop_type = extracted.property_type or "OTHER"

    governorate = normalize_governorate(candidate.governorate) or extracted.governorate
    delegation = candidate.delegation or extracted.delegation
    rooms_code = candidate.raw_rooms or extracted.rooms_code

    platform_handle: str | None = None
    if candidate.seller_platform_id:
        platform_handle = f"{candidate.source}:{candidate.seller_platform_id}"

    if phone:
        contact_mode = "PHONE"
    elif extracted.inbox_only or (
        candidate.source in {"fb_marketplace", "fb_group"} and platform_handle
    ):
        contact_mode = "INBOX_ONLY"
    else:
        contact_mode = "SOURCE_URL_FALLBACK"

    attributes = {**extracted.attributes, **candidate.attributes}
    if ocr_text:
        attributes["ocr_used"] = True

    field_hash = _compute_field_hash(
        transaction_type=tx_type,
        property_type=prop_type,
        governorate=governorate,
        delegation=delegation,
        price_tnd=price_tnd,
        surface_m2=surface_m2,
        rooms_code=rooms_code,
        phone_e164=phone,
        is_removed=candidate.is_removed,
    )

    return NormalizedListing(
        source=candidate.source,
        external_id=candidate.external_id,
        adapter_version=candidate.adapter_version,
        source_url=candidate.source_url,
        title=candidate.title,
        description=candidate.description,
        transaction_type=tx_type,
        property_type=prop_type,
        governorate=governorate,
        delegation=delegation,
        price_tnd=price_tnd,
        surface_m2=surface_m2,
        rooms_code=rooms_code,
        phone_e164=phone,
        platform_handle=platform_handle,
        seller_name=candidate.seller_name,
        contact_mode=contact_mode,
        no_agencies_declared=extracted.no_agencies_declared,
        is_shop=candidate.is_shop,
        portal_ad_count=candidate.portal_ad_count,
        is_removed=candidate.is_removed,
        images=list(candidate.images),
        image_phashes=list(candidate.image_phashes),
        published_at=candidate.published_at,
        fetched_at=candidate.fetched_at,
        canonical_field_hash=field_hash,
        attributes=attributes,
        raw_extracted={
            "price_tnd": str(price_tnd) if price_tnd is not None else None,
            "surface_m2": str(surface_m2) if surface_m2 is not None else None,
            "rooms_code": rooms_code,
            "governorate": governorate,
            "delegation": delegation,
            "phone_e164": phone,
            "inbox_only": extracted.inbox_only,
            "no_agencies_declared": extracted.no_agencies_declared,
        },
    )
