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

MUBAWAB_BASE_URL = "https://www.mubawab.tn"
MUBAWAB_ADAPTER_VERSION = "mubawab-jsonld-html-v1.0"

# Clean colon-free URLs obeying robots.txt ("Disallow: /*:")
MUBAWAB_INDEX_URLS: tuple[str, ...] = (
    "https://www.mubawab.tn/fr/cc/immobilier-a-vendre-all",
    "https://www.mubawab.tn/fr/cc/immobilier-a-louer-all",
    "https://www.mubawab.tn/fr/sc/appartements-a-vendre",
    "https://www.mubawab.tn/fr/sc/maisons-et-villas-a-vendre",
    "https://www.mubawab.tn/fr/sc/terrains-a-vendre",
    "https://www.mubawab.tn/fr/sc/appartements-a-louer",
    "https://www.mubawab.tn/fr/sc/maisons-et-villas-a-louer",
)

_MUBAWAB_ID_RE = re.compile(r"/(?:a|pa)/(\d+)/")
_PRICE_NUM_RE = re.compile(r"(\d[\d\s\u00a0\u202f.,]*)\s*(?:TND|DT)", re.I)
_SURFACE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*m²", re.I)
_CHAMBRES_RE = re.compile(r"(\d+)\s*chambre", re.I)


def _to_decimal(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    m = _PRICE_NUM_RE.search(raw)
    text = m.group(1) if m else raw
    cleaned = re.sub(r"[\s\u00a0\u202f]", "", text).replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except Exception:
        return None


def _parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _map_property_type(raw: str | None) -> str | None:
    if not raw:
        return None
    low = raw.lower()
    if "appart" in low or "studio" in low:
        return "APARTMENT"
    if "maison" in low or "villa" in low or "duplex" in low or "riad" in low:
        return "VILLA_HOUSE"
    if "terrain" in low or "ferme" in low:
        return "LAND_FARM"
    if "bureau" in low:
        return "OFFICE"
    if "local" in low or "commerc" in low:
        return "COMMERCIAL"
    return None


def _extract_listing_json_ld(tree: HTMLParser) -> dict[str, Any]:
    for node in tree.css('script[type="application/ld+json"]'):
        raw = node.text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "RealEstateListing":
            return data
    return {}


class MubawabAdapter:
    source = "mubawab"
    version = MUBAWAB_ADAPTER_VERSION
    fetch_mode = "HTTP_EMBEDDED_JSON"
    min_interval_ms = 2000

    def build_index_url(self, page: int) -> str | None:
        if 1 <= page <= len(MUBAWAB_INDEX_URLS):
            return MUBAWAB_INDEX_URLS[page - 1]
        return None

    def parse_index(self, artifact: RawArtifact) -> list[IndexCardSummary]:
        raw_bytes = read_artifact_bytes(artifact)
        tree = HTMLParser(raw_bytes)
        cards: list[IndexCardSummary] = []
        seen_ids: set[str] = set()

        for box in tree.css("div.listingBox"):
            cls = box.attributes.get("class") or ""
            if "emptyBox" in cls:
                continue
            link_el = box.css_first("a[href]")
            raw_url = (box.attributes.get("linkref") or "").strip() or (
                (link_el.attributes.get("href") or "").strip() if link_el else ""
            )
            if not raw_url or "/fr/p/" in raw_url:
                continue
            full_url = urljoin(MUBAWAB_BASE_URL, raw_url)
            m_id = _MUBAWAB_ID_RE.search(full_url)
            if not m_id:
                continue
            ext_id = m_id.group(1)
            if ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)

            title_el = box.css_first("h2, .listingTit")
            title = title_el.text(strip=True) if title_el else f"Annonce Mubawab {ext_id}"
            price_el = box.css_first(".priceTag, .price")
            price_text = price_el.text(strip=True) if price_el else ""
            listed_price = None if "consulter" in price_text.lower() else _to_decimal(price_text)

            is_promoted = ("sPremium" in cls) or ("/fr/pa/" in full_url)
            cards.append(
                IndexCardSummary(
                    source=self.source,
                    external_id=ext_id,
                    detail_url=full_url,
                    title=title,
                    listed_price_tnd=listed_price,
                    is_shop=is_promoted,
                    is_promoted=is_promoted,
                )
            )
        return cards

    def parse_detail(self, artifact: RawArtifact) -> CandidateListing:
        raw_bytes = read_artifact_bytes(artifact)
        tree = HTMLParser(raw_bytes)
        listing_ld = _extract_listing_json_ld(tree)
        h1 = tree.css_first("h1")
        if not listing_ld and h1 is None:
            raise ListingRemovedOnSourceError("Mubawab RealEstateListing JSON-LD and h1 missing")

        source_url = (
            str(listing_ld.get("url") or "").strip() or artifact.final_url or artifact.requested_url
        )
        m_id = _MUBAWAB_ID_RE.search(source_url or "")
        ext_id = m_id.group(1) if m_id else "unknown"

        title = (
            str(listing_ld.get("name") or "").strip()
            or (h1.text(strip=True) if h1 else "")
            or f"Annonce Mubawab {ext_id}"
        )
        description = str(listing_ld.get("description") or "").strip()

        price_el = tree.css_first(".orangeTit")
        raw_price: Decimal | None = None
        if price_el is not None:
            p_txt = price_el.text(strip=True)
            if "consulter" not in p_txt.lower():
                raw_price = _to_decimal(p_txt)

        loc_el = tree.css_first(".greyTit")
        governorate: str | None = None
        delegation: str | None = None
        if loc_el is not None:
            loc_txt = " ".join(loc_el.text().split()).strip()
            if " à " in loc_txt:
                left, right = loc_txt.rsplit(" à ", 1)
                delegation = left.strip() or None
                governorate = right.strip() or None
            elif loc_txt:
                delegation = loc_txt

        prop_type: str | None = None
        raw_surface: Decimal | None = None
        raw_rooms: str | None = None
        attributes: dict[str, Any] = {}
        for feat in tree.css(".adMainFeature, .adDetailFeature"):
            txt = " ".join(feat.text().split()).strip()
            if not txt:
                continue
            low = txt.lower()
            if "type de bien" in low:
                prop_type = _map_property_type(txt)
            elif "surface" in low and raw_surface is None:
                m_s = _SURFACE_RE.search(txt)
                if m_s:
                    raw_surface = _to_decimal(m_s.group(1))
            elif "chambre" in low and raw_rooms is None:
                m_c = _CHAMBRES_RE.search(txt)
                if m_c:
                    raw_rooms = f"S+{m_c.group(1)}"
            attributes.setdefault("features", []).append(txt)

        raw_tx: str | None = None
        url_low = (source_url or "").lower()
        if "vacances" in url_low:
            raw_tx = "SHORT_RENT"
        elif "a-louer" in url_low or "location" in url_low:
            raw_tx = "RENT"
        elif "a-vendre" in url_low or "vente" in url_low:
            raw_tx = "SALE"

        biz_el = tree.css_first(".businessName")
        seller_name: str | None = None
        is_shop = False
        if biz_el is not None:
            biz_txt = " ".join(biz_el.text().split()).strip()
            if biz_txt:
                if "particulier" in biz_txt.lower():
                    is_shop = False
                    seller_name = (
                        re.sub(r"\bparticulier\b", "", biz_txt, flags=re.I).strip() or None
                    )
                else:
                    is_shop = True
                    seller_name = biz_txt

        raw_imgs = listing_ld.get("image") or []
        if isinstance(raw_imgs, str):
            raw_imgs = [raw_imgs]
        images = [str(u).strip() for u in raw_imgs if u]

        published_at = _parse_date(listing_ld.get("dateModified") or listing_ld.get("datePosted"))

        return CandidateListing(
            source=self.source,
            external_id=ext_id,
            adapter_version=self.version,
            source_url=source_url,
            title=title,
            description=description,
            raw_price=raw_price,
            raw_surface_m2=raw_surface,
            raw_rooms=raw_rooms,
            raw_transaction_type=raw_tx,
            raw_property_type=prop_type,
            governorate=governorate,
            delegation=delegation,
            seller_name=seller_name,
            is_shop=is_shop,
            images=images,
            published_at=published_at,
            fetched_at=artifact.fetched_at,
            attributes=attributes,
            raw_payload={"json_ld": listing_ld},
        )
