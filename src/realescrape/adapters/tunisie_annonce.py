from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from realescrape.adapters.base import (
    CandidateListing,
    IndexCardSummary,
    ListingRemovedOnSourceError,
)
from realescrape.db.models import RawArtifact
from realescrape.fetch.artifacts import read_artifact_bytes

TUNISIE_ANNONCE_BASE_URL = "http://www.tunisie-annonce.com"
TUNISIE_ANNONCE_ADAPTER_VERSION = "tunisie-annonce-html-v1.0"

_PRICE_NUM_RE = re.compile(r"(\d[\d\s\u00a0\u202f.,]*)")
_DATE_DMY_RE = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
_ROOMS_PIECES_RE = re.compile(r"(\d+)\s*pi[eè]ce", re.I)


def _decode_html(raw_bytes: bytes, content_type: str | None) -> str:
    ct = (content_type or "").lower()
    if "utf-8" in ct or "utf8" in ct:
        return raw_bytes.decode("utf-8", errors="replace")
    return raw_bytes.decode("cp1252", errors="replace")


def _to_decimal(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    m = _PRICE_NUM_RE.search(raw)
    if not m:
        return None
    cleaned = re.sub(r"[\s\u00a0\u202f]", "", m.group(1)).replace(",", ".")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except Exception:
        return None


def _parse_dmy(raw: str | None) -> datetime | None:
    if not raw:
        return None
    m = _DATE_DMY_RE.search(raw)
    if not m:
        return None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return datetime(year, month, day, tzinfo=UTC)
    except ValueError:
        return None


def _extract_cod_ann(href: str) -> str | None:
    qs = parse_qs(urlparse(href).query)
    vals = qs.get("cod_ann")
    if vals and vals[0].strip().isdigit():
        return vals[0].strip()
    return None


def _map_category(cat_text: str) -> tuple[str | None, str | None, str | None]:
    parts = [p.strip() for p in cat_text.split(">") if p.strip()]
    joined_low = cat_text.lower()
    if parts and parts[0].lower().startswith("demande"):
        raise ListingRemovedOnSourceError(f"Skipping buyer demand listing: {cat_text}")

    tx: str | None = None
    if "vacance" in joined_low:
        tx = "SHORT_RENT"
    elif "vente" in joined_low or ("terrain" in joined_low and "location" not in joined_low):
        tx = "SALE"
    elif "location" in joined_low or "partage" in joined_low or "coloc" in joined_low:
        tx = "RENT"

    prop_type: str | None = None
    if "appart" in joined_low or "studio" in joined_low:
        prop_type = "APARTMENT"
    elif "maison" in joined_low or "villa" in joined_low:
        prop_type = "VILLA_HOUSE"
    elif "terrain" in joined_low or "ferme" in joined_low:
        prop_type = "LAND_FARM"
    elif "bureau" in joined_low:
        prop_type = "OFFICE"
    elif "surface" in joined_low or "local" in joined_low or "commerc" in joined_low:
        prop_type = "COMMERCIAL"

    rooms: str | None = None
    m = _ROOMS_PIECES_RE.search(cat_text)
    if m:
        nb = int(m.group(1))
        if 1 <= nb <= 7:
            rooms = f"S+{max(0, nb - 1)}"
    return tx, prop_type, rooms


class TunisieAnnonceAdapter:
    source = "tunisie_annonce"
    version = TUNISIE_ANNONCE_ADAPTER_VERSION
    fetch_mode = "HTTP_STATIC_HTML"
    min_interval_ms = 1800

    def build_index_url(self, page: int) -> str:
        # rech_typ_cli=1 (Particulier), rech_order_by=11 (Publiée de + à -)
        return (
            f"{TUNISIE_ANNONCE_BASE_URL}/AnnoncesImmobilier.asp"
            f"?rech_cod_cat=1&rech_cod_pay=TN&rech_typ_cli=1&rech_order_by=11&rech_page_num={page}"
        )

    def parse_index(self, artifact: RawArtifact) -> list[IndexCardSummary]:
        html = _decode_html(read_artifact_bytes(artifact), artifact.content_type)
        tree = HTMLParser(html)
        cards: list[IndexCardSummary] = []
        seen_ids: set[str] = set()

        for row in tree.css("tr.Tableau1"):
            link = row.css_first('a[href*="Details_Annonces_Immobilier"]')
            if link is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            cod_ann = _extract_cod_ann(href)
            if not cod_ann or cod_ann in seen_ids:
                continue
            seen_ids.add(cod_ann)

            cells = [td.text(strip=True) for td in row.css("td") if td.text(strip=True)]
            delegation = cells[0] if len(cells) >= 1 else None
            title = link.text(strip=True) or (cells[3] if len(cells) >= 4 else f"Annonce {cod_ann}")
            listed_price = _to_decimal(cells[-2]) if len(cells) >= 2 else None
            published_at = _parse_dmy(cells[-1]) if cells else None

            detail_url = (
                f"{TUNISIE_ANNONCE_BASE_URL}/Details_Annonces_Immobilier.asp?cod_ann={cod_ann}"
            )
            cards.append(
                IndexCardSummary(
                    source=self.source,
                    external_id=cod_ann,
                    detail_url=detail_url,
                    title=title,
                    listed_price_tnd=listed_price,
                    published_at=published_at,
                    delegation=delegation,
                )
            )
        return cards

    def parse_detail(self, artifact: RawArtifact) -> CandidateListing:
        html = _decode_html(read_artifact_bytes(artifact), artifact.content_type)
        tree = HTMLParser(html)

        field_cells = tree.css("td.da_field_text")
        if not field_cells:
            raise ListingRemovedOnSourceError("Tunisie-Annonce detail fields missing")

        fields: dict[str, str] = {}
        contact_row_text = ""
        for tr in tree.css("tr"):
            tds = tr.css("td")
            if len(tds) < 2:
                continue
            label = " ".join(tds[0].text().split()).rstrip(":").strip().lower()
            value = " ".join(tds[1].text().split()).strip()
            if label and value and label not in fields:
                fields[label] = value
            row_text = " ".join(tr.text().split())
            if "contact" in row_text.lower() and (
                "particulier" in row_text.lower() or "professionnel" in row_text.lower()
            ):
                contact_row_text = row_text

        cat_text = fields.get("catégorie") or fields.get("categorie") or ""
        raw_tx, prop_type, rooms_code = _map_category(cat_text)

        loc_text = fields.get("localisation") or ""
        loc_parts = [p.strip() for p in loc_text.split(">") if p.strip()]
        governorate = loc_parts[1] if len(loc_parts) >= 2 else None
        delegation = loc_parts[2] if len(loc_parts) >= 3 else None
        attributes: dict[str, Any] = {}
        if len(loc_parts) >= 4:
            attributes["neighborhood"] = loc_parts[3]
        if cat_text:
            attributes["raw_category"] = cat_text

        raw_surface = _to_decimal(fields.get("surface"))
        raw_price = _to_decimal(fields.get("prix"))
        description = fields.get("texte") or ""
        published_at = _parse_dmy(
            fields.get("modifiée le") or fields.get("modifiee le") or fields.get("insérée le")
        )

        # Contact phone (normalizer handles double "+216+216 25 682 682")
        phone: str | None = None
        for sel in ("span.da_contact_value", "li.phone", "li.cellphone"):
            el = tree.css_first(sel)
            if el is not None:
                candidate_phone = " ".join(el.text().split()).strip()
                if any(ch.isdigit() for ch in candidate_phone):
                    phone = candidate_phone
                    break

        is_shop = "professionnel" in contact_row_text.lower()

        # Title extraction
        entete = tree.css_first("td.da_entete, tr.da_entete")
        title = " ".join(entete.text().split()).strip() if entete else ""
        if not title:
            title_el = tree.css_first("title")
            if title_el:
                title = title_el.text(strip=True).split("-")[0].strip()
        if not title:
            title = (description.splitlines()[0] if description else "Annonce Tunisie-Annonce")[
                :160
            ]

        source_url = artifact.final_url or artifact.requested_url or ""
        ext_id = _extract_cod_ann(source_url) or "unknown"

        images: list[str] = []
        seen_imgs: set[str] = set()
        for img in tree.css("img[src]"):
            src = (img.attributes.get("src") or "").strip()
            low = src.lower()
            if "/photos/" in low or "/upload" in low:
                full = urljoin(f"{TUNISIE_ANNONCE_BASE_URL}/", src)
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
            raw_rooms=rooms_code,
            raw_transaction_type=raw_tx,
            raw_property_type=prop_type,
            governorate=governorate,
            delegation=delegation,
            raw_phone=phone,
            is_shop=is_shop,
            images=images,
            published_at=published_at,
            fetched_at=artifact.fetched_at,
            attributes=attributes,
            raw_payload={"fields": fields, "contact_row": contact_row_text},
        )
