from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from realescrape.adapters.base import (
    CandidateListing,
    IndexCardSummary,
    ListingRemovedOnSourceError,
)
from realescrape.db.models import RawArtifact
from realescrape.fetch.artifacts import read_artifact_bytes

MENZILI_BASE_URL = "https://www.menzili.tn"
MENZILI_ADAPTER_VERSION = "menzili-jsonld-html-v1.0"

_MENZILI_ID_RE = re.compile(r"-([a-z0-9]{15,32})/?$", re.I)
_PRICE_DT_RE = re.compile(r"(\d[\d\s\u00a0\u202f.,]*)\s*DT", re.I)
_SURFACE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*m²", re.I)
_SELLER_BADGE_RE = re.compile(r"·\s*(agence|promoteur|particulier)\b", re.I)


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    cleaned = re.sub(r"[\s\u00a0\u202f]", "", str(val)).replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except Exception:
        return None


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _extract_id(url: str) -> str:
    path = urlparse(url).path
    m = _MENZILI_ID_RE.search(path)
    if m:
        return m.group(1)
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:24]


def _map_property_type(raw: str | None) -> str | None:
    if not raw:
        return None
    low = raw.lower()
    if "appart" in low or "studio" in low:
        return "APARTMENT"
    if "maison" in low or "villa" in low or "duplex" in low:
        return "VILLA_HOUSE"
    if "terrain" in low or "ferme" in low:
        return "LAND_FARM"
    if "bureau" in low:
        return "OFFICE"
    if "local" in low or "commerc" in low or "depot" in low or "dépôt" in low:
        return "COMMERCIAL"
    return None


def _extract_json_ld_blocks(tree: HTMLParser) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for node in tree.css('script[type="application/ld+json"]'):
        raw = node.text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            if "@graph" in data and isinstance(data["@graph"], list):
                blocks.extend(item for item in data["@graph"] if isinstance(item, dict))
            else:
                blocks.append(data)
        elif isinstance(data, list):
            blocks.extend(item for item in data if isinstance(item, dict))
    return blocks


def _extract_phone_from_links(tree: HTMLParser) -> str | None:
    for a in tree.css('a[href^="tel:"]'):
        href = (a.attributes.get("href") or "").strip()
        val = href[4:].strip()
        if val:
            return val
    for a in tree.css('a[href*="wa.me/"]'):
        href = a.attributes.get("href") or ""
        m = re.search(r"wa\.me/(\d{8,14})", href)
        if m:
            return m.group(1)
    return None


class MenziliAdapter:
    source = "menzili"
    version = MENZILI_ADAPTER_VERSION
    fetch_mode = "HTTP_EMBEDDED_JSON"
    min_interval_ms = 1500

    def build_index_url(self, page: int) -> str:
        # Obey robots.txt: never use ?transaction=, ?typeBien=, ?prixMin=, or ?prixMax=
        if page <= 1:
            return f"{MENZILI_BASE_URL}/annonces"
        return f"{MENZILI_BASE_URL}/annonces?page={page}"

    def parse_index(self, artifact: RawArtifact) -> list[IndexCardSummary]:
        raw_bytes = read_artifact_bytes(artifact)
        tree = HTMLParser(raw_bytes)
        cards: list[IndexCardSummary] = []
        seen_ids: set[str] = set()

        for article in tree.css("article"):
            link = article.css_first('a[href*="/annonces/"]')
            if link is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            if not href:
                continue
            detail_url = urljoin(MENZILI_BASE_URL, href)
            ext_id = _extract_id(detail_url)
            if ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)

            text = " ".join(article.text().split())
            title_el = article.css_first("h2, h3")
            title = title_el.text(strip=True) if title_el else link.text(strip=True)
            title = (title or text[:120]).strip()

            price_match = _PRICE_DT_RE.search(text)
            listed_price = _to_decimal(price_match.group(1)) if price_match else None

            low_text = text.lower()
            is_shop = ("agence" in low_text or "promoteur" in low_text) and (
                "particulier" not in low_text
            )
            cards.append(
                IndexCardSummary(
                    source=self.source,
                    external_id=ext_id,
                    detail_url=detail_url,
                    title=title,
                    listed_price_tnd=listed_price,
                    is_shop=is_shop,
                )
            )
        return cards

    def parse_detail(self, artifact: RawArtifact) -> CandidateListing:
        raw_bytes = read_artifact_bytes(artifact)
        tree = HTMLParser(raw_bytes)
        blocks = _extract_json_ld_blocks(tree)

        product: dict[str, Any] = {}
        breadcrumb: dict[str, Any] = {}
        for block in blocks:
            btype = block.get("@type")
            if btype == "Product" and not product:
                product = block
            elif btype == "BreadcrumbList" and not breadcrumb:
                breadcrumb = block

        h1 = tree.css_first("h1")
        if not product and h1 is None:
            raise ListingRemovedOnSourceError("Menzili Product JSON-LD and h1 missing")

        source_url = (
            str(product.get("url") or "").strip() or artifact.final_url or artifact.requested_url
        )
        ext_id = str(product.get("sku") or "").strip() or _extract_id(source_url or "")
        title = (
            str(product.get("name") or "").strip()
            or (h1.text(strip=True) if h1 else "")
            or "Annonce Menzili"
        )
        description = str(product.get("description") or "").strip()

        raw_price: Decimal | None = None
        raw_tx: str | None = None
        offers = product.get("offers")
        if isinstance(offers, dict):
            raw_price = _to_decimal(offers.get("price"))
            bf = str(offers.get("businessFunction") or "").lower()
            if "sell" in bf:
                raw_tx = "SALE"
            elif "leaseout" in bf or "rent" in bf:
                raw_tx = "RENT"

        raw_surface: Decimal | None = None
        raw_rooms: str | None = None
        governorate: str | None = None
        delegation: str | None = None
        attributes: dict[str, Any] = {}

        for prop in product.get("additionalProperty") or []:
            if not isinstance(prop, dict):
                continue
            name = str(prop.get("name") or "").strip()
            val = prop.get("value")
            if not name or val is None:
                continue
            low = name.lower()
            attributes[name] = val
            if "surface" in low:
                raw_surface = _to_decimal(val)
            elif "chambre" in low and str(val).strip().isdigit():
                raw_rooms = f"S+{str(val).strip()}"
            elif "gouvernorat" in low:
                governorate = str(val).strip() or None
            elif "ville" in low:
                delegation = str(val).strip() or None

        if not governorate or not delegation:
            for item in breadcrumb.get("itemListElement") or []:
                if not isinstance(item, dict):
                    continue
                pos = item.get("position")
                name = str(item.get("name") or "").strip() or None
                if pos == 3 and not governorate and name:
                    governorate = name
                elif pos == 4 and not delegation and name:
                    delegation = name

        # Strip scripts/footer when checking visible seller badges and short-rent phrases
        main_el = tree.css_first("main") or tree.body
        visible_text = ""
        if main_el is not None:
            parts: list[str] = []
            for node in main_el.css("p, span, div, a, h1, h2, h3"):
                if node.tag == "div":
                    continue
                t = node.text(strip=True)
                if t:
                    parts.append(t)
            visible_text = " ".join(parts)

        low_vis = f"{title} {description} {visible_text}".lower()
        if "location courte durée" in low_vis or "location vacances" in low_vis:
            raw_tx = "SHORT_RENT"

        if raw_surface is None:
            m_surf = _SURFACE_RE.search(visible_text)
            if m_surf:
                raw_surface = _to_decimal(m_surf.group(1))

        prop_type = _map_property_type(str(product.get("category") or ""))
        phone = _extract_phone_from_links(tree)

        is_shop = False
        seller_match = _SELLER_BADGE_RE.search(visible_text)
        if seller_match:
            role = seller_match.group(1).lower()
            is_shop = role in {"agence", "promoteur"}

        raw_imgs = product.get("image") or []
        if isinstance(raw_imgs, str):
            raw_imgs = [raw_imgs]
        images = [str(u).strip() for u in raw_imgs if u]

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
            raw_phone=phone,
            is_shop=is_shop,
            images=images,
            published_at=_parse_iso(product.get("datePosted")),
            fetched_at=artifact.fetched_at,
            attributes=attributes,
            raw_payload={"product": product, "breadcrumb": breadcrumb},
        )
