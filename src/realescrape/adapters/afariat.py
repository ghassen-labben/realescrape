from __future__ import annotations

import json
import re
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

AFARIAT_BASE_URL = "https://afariat.com"
AFARIAT_ADAPTER_VERSION = "afariat-html-v1.0"

_AFARIAT_ID_RE = re.compile(r"-([0-9a-f]{8,24})\.html$", re.I)
_PRICE_DT_RE = re.compile(r"(\d[\d\s\u00a0\u202f.,]*)\s*DT", re.I)
_SURFACE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*m²", re.I)


def _to_decimal(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    cleaned = re.sub(r"[\s\u00a0\u202f]", "", raw).replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except Exception:
        return None


def _extract_id(url: str) -> str | None:
    m = _AFARIAT_ID_RE.search(url.split("?", 1)[0])
    return m.group(1) if m else None


def _extract_breadcrumb_location(tree: HTMLParser) -> tuple[str | None, str | None]:
    for node in tree.css('script[type="application/ld+json"]'):
        raw = node.text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = data.get("@graph", [data]) if isinstance(data, dict) else []
        for entry in items:
            if not isinstance(entry, dict) or entry.get("@type") != "BreadcrumbList":
                continue
            gov: str | None = None
            deleg: str | None = None
            for elem in entry.get("itemListElement") or []:
                if not isinstance(elem, dict):
                    continue
                pos = elem.get("position")
                name = str(elem.get("name") or "").strip() or None
                if pos == 4 and name:
                    gov = name
                elif pos == 5 and name:
                    deleg = name
            if gov or deleg:
                return gov, deleg
    return None, None


class AfariatAdapter:
    source = "afariat"
    version = AFARIAT_ADAPTER_VERSION
    fetch_mode = "HTTP_STATIC_HTML"
    min_interval_ms = 1800

    def build_index_url(self, page: int) -> str:
        # Never call /advertiser-contact or other paths disallowed by robots.txt
        if page <= 1:
            return f"{AFARIAT_BASE_URL}/particulier/immobilier"
        return f"{AFARIAT_BASE_URL}/particulier/immobilier/{page}"

    def parse_index(self, artifact: RawArtifact) -> list[IndexCardSummary]:
        raw_bytes = read_artifact_bytes(artifact)
        tree = HTMLParser(raw_bytes)
        cards: list[IndexCardSummary] = []
        seen_ids: set[str] = set()

        for card in tree.css("div.card.h-100"):
            link = card.css_first('a[href*="/annonce-"]')
            if link is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            ext_id = _extract_id(href)
            if not ext_id or ext_id in seen_ids:
                continue
            seen_ids.add(ext_id)

            detail_url = urljoin(AFARIAT_BASE_URL, href)
            title_el = card.css_first("h2, h3, h4, .card-title")
            title = (title_el.text(strip=True) if title_el else link.text(strip=True)) or (
                f"Annonce Afariat {ext_id}"
            )
            card_text = " ".join(card.text().split())
            m_price = _PRICE_DT_RE.search(card_text)
            listed_price = _to_decimal(m_price.group(1)) if m_price else None
            is_shop = any(b.text(strip=True).upper() == "PRO" for b in card.css(".badge"))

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
        h1 = tree.css_first("h1")
        if h1 is None:
            raise ListingRemovedOnSourceError("Afariat listing h1 missing")

        source_url = artifact.final_url or artifact.requested_url or ""
        ext_id = _extract_id(source_url) or "unknown"
        title = h1.text(strip=True)

        desc_el = tree.css_first("p.p-3.bg-light.rounded-lg.shadow-2")
        description = " ".join(desc_el.text().split()).strip() if desc_el else ""

        governorate, delegation = _extract_breadcrumb_location(tree)

        price_el = tree.css_first("h3.fw-bolder.text-primary, .price")
        raw_price: Decimal | None = None
        if price_el is not None:
            m_price = _PRICE_DT_RE.search(price_el.text(strip=True))
            if m_price:
                raw_price = _to_decimal(m_price.group(1))

        # Parse criteria tokens
        criteria_tokens = [el.text(strip=True) for el in tree.css("small.fw-bold")]
        raw_tx: str | None = None
        prop_type: str | None = None
        raw_surface: Decimal | None = None
        attributes: dict[str, Any] = {}
        for tok in criteria_tokens:
            low = tok.lower()
            if low == "demande":
                raise ListingRemovedOnSourceError("Skipping Afariat demand listing")
            if low in {"vente", "à vendre", "a vendre"}:
                raw_tx = "SALE"
            elif "vacance" in low or "courte" in low:
                raw_tx = "SHORT_RENT"
            elif low in {"location", "à louer", "a louer"}:
                raw_tx = "RENT"
            elif "appart" in low:
                prop_type = "APARTMENT"
            elif "maison" in low or "villa" in low:
                prop_type = "VILLA_HOUSE"
            elif "terrain" in low or "ferme" in low:
                prop_type = "LAND_FARM"
            elif "bureau" in low:
                prop_type = "OFFICE"
            elif "local" in low or "commerc" in low:
                prop_type = "COMMERCIAL"
            elif raw_surface is None:
                m_surf = _SURFACE_RE.search(tok)
                if m_surf:
                    raw_surface = _to_decimal(m_surf.group(1))
        if criteria_tokens:
            attributes["criteria"] = criteria_tokens

        # Advertiser box (never request /advertiser-contact)
        seller_name: str | None = None
        is_shop = False
        for card in tree.css(".card"):
            txt = card.text(strip=True)
            if "Contacter l'annonceur" in txt or "Contacter l’annonceur" in txt:
                name_el = card.css_first("h5.mb-1, h5")
                if name_el:
                    seller_name = name_el.text(strip=True) or None
                is_shop = any(b.text(strip=True).upper() == "PRO" for b in card.css(".badge"))
                break

        images: list[str] = []
        seen_imgs: set[str] = set()
        for img in tree.css('img[src*="uploads/photos/"]'):
            src = (img.attributes.get("src") or "").strip()
            if not src:
                continue
            full = urljoin(AFARIAT_BASE_URL, src)
            if "search_details" in full and full not in seen_imgs:
                seen_imgs.add(full)
                images.append(full)
        if not images:
            for img in tree.css('img[src*="uploads/photos/"]'):
                src = (img.attributes.get("src") or "").strip()
                if not src:
                    continue
                full = urljoin(AFARIAT_BASE_URL, src)
                if full not in seen_imgs:
                    seen_imgs.add(full)
                    images.append(full)

        return CandidateListing(
            source=self.source,
            external_id=ext_id,
            adapter_version=self.version,
            source_url=source_url or None,
            title=title,
            description=description,
            raw_price=raw_price,
            raw_surface_m2=raw_surface,
            raw_transaction_type=raw_tx,
            raw_property_type=prop_type,
            governorate=governorate,
            delegation=delegation,
            seller_name=seller_name,
            is_shop=is_shop,
            images=images,
            fetched_at=artifact.fetched_at,
            attributes=attributes,
            raw_payload={"criteria": criteria_tokens, "seller_name": seller_name},
        )
