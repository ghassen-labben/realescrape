from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from realescrape.adapters.base import (
    CandidateListing,
    IndexCardSummary,
    ListingRemovedOnSourceError,
)
from realescrape.db.models import RawArtifact
from realescrape.fetch.artifacts import read_artifact_bytes

TAYARA_BASE_URL = "https://www.tayara.tn"
TAYARA_ADAPTER_VERSION = "tayara-next-data-v1.0"

_ITEM_ID_RE = re.compile(r"/item/[^/]+/(?:[^/]+/)*([0-9a-f]{24})/?$", re.I)

_SUBCATEGORY_MAP = {
    "60be84bd50ab95b45b08a09c": "APARTMENT",
    "60be84bd50ab95b45b08a09e": "VILLA_HOUSE",
    "60be84be50ab95b45b08a0a1": "LAND_FARM",
    "60be84be50ab95b45b08a0a0": "OFFICE",
    "60be84be50ab95b45b08a09f": "COMMERCIAL",
}


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        cleaned = str(val).replace(" ", "").replace(",", ".")
        return Decimal(cleaned)
    except Exception:
        return None


def _extract_next_data(html_bytes: bytes) -> dict[str, Any]:
    tree = HTMLParser(html_bytes)
    node = tree.css_first("script#__NEXT_DATA__")
    if node is None:
        raise ValueError("Missing __NEXT_DATA__ script tag in Tayara HTML")
    return json.loads(node.text(strip=False))


def _extract_item_hrefs(html_bytes: bytes) -> dict[str, str]:
    tree = HTMLParser(html_bytes)
    href_map: dict[str, str] = {}
    for anchor in tree.css("a[href]"):
        href = anchor.attributes.get("href") or ""
        if not href.startswith("/item/"):
            continue
        match = _ITEM_ID_RE.search(href)
        if match:
            href_map.setdefault(match.group(1), urljoin(TAYARA_BASE_URL, href))
    return href_map


def _slugify_segment(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "annonce"


class TayaraAdapter:
    source = "tayara"
    version = TAYARA_ADAPTER_VERSION
    fetch_mode = "HTTP_EMBEDDED_JSON"
    min_interval_ms = 1500

    def build_index_url(self, page: int) -> str:
        return f"{TAYARA_BASE_URL}/listing/c/immobilier/?page={page}"

    def parse_index(self, artifact: RawArtifact) -> list[IndexCardSummary]:
        raw_bytes = read_artifact_bytes(artifact)
        data = _extract_next_data(raw_bytes)
        href_map = _extract_item_hrefs(raw_bytes)
        hits = (
            data.get("props", {})
            .get("pageProps", {})
            .get("searchedListingsAction", {})
            .get("newHits", [])
        )
        cards: list[IndexCardSummary] = []
        for hit in hits:
            ext_id = str(hit.get("id") or "").strip()
            if not ext_id:
                continue
            title = str(hit.get("title") or "").strip()
            meta = hit.get("metadata") or {}
            pub = meta.get("publisher") or {}
            loc = hit.get("location") or {}
            gov = (loc.get("governorate") or "").strip() or None
            deleg = (loc.get("delegation") or "").strip() or None
            fallback_url = f"{TAYARA_BASE_URL}/item/immobilier/{_slugify_segment(title)}/{ext_id}/"
            cards.append(
                IndexCardSummary(
                    source=self.source,
                    external_id=ext_id,
                    detail_url=href_map.get(ext_id, fallback_url),
                    title=title,
                    listed_price_tnd=_to_decimal(hit.get("price")),
                    published_at=_parse_iso(meta.get("publishedOn")),
                    is_shop=bool(pub.get("isShop")),
                    publisher_id=(pub.get("id") or "").strip() or None,
                    publisher_name=(pub.get("name") or "").strip() or None,
                    governorate=gov,
                    delegation=deleg,
                )
            )
        return cards

    def parse_detail(self, artifact: RawArtifact) -> CandidateListing:
        raw_bytes = read_artifact_bytes(artifact)
        data = _extract_next_data(raw_bytes)
        page_props = data.get("props", {}).get("pageProps", {})
        ad = page_props.get("adDetails") or {}
        user = page_props.get("adUserData") or {}
        count_ad_by_user = int(page_props.get("countAdByUser") or 0)

        ext_id = str(ad.get("id") or "").strip()
        if data.get("page") in {"/404", "/_error"} or not ad or not ext_id:
            raise ListingRemovedOnSourceError("Tayara adDetails missing or 404 page")

        raw_tx: str | None = None
        raw_surface: Decimal | None = None
        raw_rooms: str | None = None
        attributes: dict[str, Any] = {}
        for param in ad.get("adParams") or []:
            label = str(param.get("label") or "").strip()
            value = param.get("value")
            if not label:
                continue
            attributes[label] = value
            low_label = label.lower()
            if "transaction" in low_label and value:
                val_low = str(value).lower()
                if "vendre" in val_low:
                    raw_tx = "SALE"
                elif "louer" in val_low:
                    raw_tx = "RENT"
            elif "superficie" in low_label:
                raw_surface = _to_decimal(value)
            elif "chambre" in low_label and value is not None:
                ch_val = str(value).strip()
                if ch_val.isdigit():
                    raw_rooms = f"S+{ch_val}"

        loc = ad.get("location") or {}
        gov = (loc.get("governorate") or "").strip() or None
        deleg = (loc.get("delegation") or "").strip() or None

        subcat_id = str(ad.get("subCategoryId") or "")
        prop_type = _SUBCATEGORY_MAP.get(subcat_id)
        if prop_type is None and artifact.final_url:
            url_low = artifact.final_url.lower()
            if "/appartements/" in url_low:
                prop_type = "APARTMENT"
            elif "/maisons-et-villas/" in url_low:
                prop_type = "VILLA_HOUSE"
            elif "/terrains-et-fermes/" in url_low:
                prop_type = "LAND_FARM"
            elif "/bureaux-et-plateaux/" in url_low:
                prop_type = "OFFICE"
            elif "/locations-de-vacances/" in url_low:
                prop_type = "APARTMENT"
                raw_tx = raw_tx or "SHORT_RENT"

        pub = ad.get("publisher") or {}
        seller_id = (user.get("id") or pub.get("id") or "").strip() or None
        seller_name = (user.get("fullname") or "").strip() or None
        phone = (ad.get("phone") or user.get("phonenumber") or "").strip() or None
        is_removed = bool(ad.get("sold")) or bool(ad.get("deleted"))

        return CandidateListing(
            source=self.source,
            external_id=ext_id,
            adapter_version=self.version,
            source_url=artifact.final_url or artifact.requested_url,
            title=str(ad.get("title") or "").strip(),
            description=str(ad.get("description") or "").strip(),
            raw_price=_to_decimal(ad.get("price")),
            raw_surface_m2=raw_surface,
            raw_rooms=raw_rooms,
            raw_transaction_type=raw_tx,
            raw_property_type=prop_type,
            governorate=gov,
            delegation=deleg,
            raw_phone=phone,
            seller_platform_id=seller_id,
            seller_name=seller_name,
            is_shop=bool(user.get("isShop")),
            portal_ad_count=count_ad_by_user,
            is_removed=is_removed,
            images=[str(u) for u in (ad.get("images") or []) if u],
            published_at=_parse_iso(ad.get("publishedOn")),
            fetched_at=artifact.fetched_at,
            attributes=attributes,
            raw_payload={"adDetails": ad, "adUserData": user, "countAdByUser": count_ad_by_user},
        )
