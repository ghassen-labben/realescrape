from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy.orm import Session

from realescrape.db.models import LLMExtractionCache

EXTRACTOR_VERSION = "tn-unstructured-v1.0"

_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


class LLMExtractorProtocol(Protocol):
    def extract(self, text: str) -> dict[str, Any]: ...


@dataclass(slots=True)
class UnstructuredFields:
    transaction_type: str | None = None
    property_type: str | None = None
    governorate: str | None = None
    delegation: str | None = None
    price_tnd: Decimal | None = None
    surface_m2: Decimal | None = None
    rooms_code: str | None = None
    phone_e164: str | None = None
    inbox_only: bool = False
    no_agencies_declared: bool = False
    attributes: dict[str, Any] = field(default_factory=dict)


def normalize_digits(text: str) -> str:
    return text.translate(_DIGIT_TRANS)


def _parse_number_str(raw: str, *, allow_thousands: bool = True) -> Decimal | None:
    cleaned = raw.strip().replace("\u00a0", " ").replace(" ", "")
    if not cleaned:
        return None
    if allow_thousands and re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "").replace(",", "")
    else:
        if "," in cleaned and "." in cleaned:
            cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            parts = cleaned.split(",")
            if len(parts) == 2 and len(parts[1]) <= 2:
                cleaned = cleaned.replace(",", ".")
            else:
                cleaned = cleaned.replace(",", "")
        elif cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "")
    try:
        return Decimal(cleaned)
    except Exception:
        return None


_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+216|00216)?[\s.\-]*([24579]\d[\s.\-]*\d{3}[\s.\-]*\d{3})(?!\d)"
)
_UNIT_AFTER_PHONE_RE = re.compile(
    r"^\s*(?:dt|tnd|dinars?|dinar|دينار|د\.ت|مليون|malyoun|millions?|m2|m²|متر)",
    re.I,
)


def normalize_tn_phone(raw: str | None) -> str | None:
    if not raw:
        return None
    text = normalize_digits(raw)
    digits = re.sub(r"\D", "", text)
    if digits.startswith("216216") and len(digits) == 14:
        digits = digits[6:]
    elif digits.startswith("00216"):
        digits = digits[5:]
    elif digits.startswith("216") and len(digits) == 11:
        digits = digits[3:]
    if len(digits) == 8 and digits[0] in "24579":
        return f"+216{digits}"
    return None


def _extract_phone(text: str) -> str | None:
    for match in _PHONE_RE.finditer(text):
        trailing = text[match.end() : match.end() + 20]
        if _UNIT_AFTER_PHONE_RE.match(trailing):
            continue
        digits = re.sub(r"\D", "", match.group(1))
        if len(digits) == 8 and digits[0] in "24579":
            return f"+216{digits}"
    return None


_MILLIARD_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:milliards?|مليار)(?:\s*(?:et|و)?\s*(\d{1,3}))?",
    re.I,
)
_MILLION_EXPLICIT_TND_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:millions?|malyoun|مليون)\s*(?:de\s*)?(?:dinars?|dt|tnd|دينار)",
    re.I,
)
_MILLION_SLANG_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:millions?|malyoun|malion|مليون|ملاين)(?!\s*(?:de\s*)?(?:dinars?|dt|tnd|دينار))",
    re.I,
)
_THOUSAND_DINARS_RE = re.compile(
    r"(\d+(?:[\s.,]\d{3})*(?:[.,]\d{1,2})?)\s*(?:ألف|الف|mille|mil)\s*(?:de\s*)?(?:dinars?|dt|tnd|دينار)?",
    re.I,
)
_DIRECT_TND_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[\s.,]\d{3})+|\d+(?:[.,]\d{1,2})?)\s*(?:dt|tnd|dinars?|dinar|دينار|د\.ت)(?:/\s*mois|\b|[^\w]|$)",
    re.I,
)


def _extract_price_tnd(text: str) -> Decimal | None:
    m = _MILLIARD_RE.search(text)
    if m:
        base = _parse_number_str(m.group(1), allow_thousands=False)
        if base is not None:
            total = base * Decimal(1_000_000)
            if m.group(2):
                total += Decimal(int(m.group(2))) * Decimal(1_000)
            return total.quantize(Decimal("0.01"))

    m = _MILLION_EXPLICIT_TND_RE.search(text)
    if m:
        base = _parse_number_str(m.group(1), allow_thousands=False)
        if base is not None:
            return (base * Decimal(1_000_000)).quantize(Decimal("0.01"))

    m = _MILLION_SLANG_RE.search(text)
    if m:
        base = _parse_number_str(m.group(1), allow_thousands=False)
        if base is not None:
            # Tunisian Derja millimes slang: "320 مليون" / "320 malyoun" = 320,000 TND.
            return (base * Decimal(1_000)).quantize(Decimal("0.01"))

    m = _THOUSAND_DINARS_RE.search(text)
    if m:
        base = _parse_number_str(m.group(1))
        if base is not None:
            return (base * Decimal(1_000)).quantize(Decimal("0.01"))

    candidates: list[Decimal] = []
    for m in _DIRECT_TND_RE.finditer(text):
        val = _parse_number_str(m.group(1))
        if val is not None and val >= Decimal("100"):
            candidates.append(val.quantize(Decimal("0.01")))
    if candidates:
        # Ignore small ancillary fees (e.g. "frais de syndic inclus (80 DT)").
        return max(candidates)
    return None


_SURFACE_HECTARE_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:hectares?|ha\b|هكتار)",
    re.I,
)
_SURFACE_M2_RE = re.compile(
    r"(\d+(?:[\s.,]\d{3})*(?:[.,]\d{1,2})?)\s*(?:m²|m2|م²|متر\s*مربع|متر)",
    re.I,
)


def _extract_surface_m2(text: str) -> Decimal | None:
    m = _SURFACE_HECTARE_RE.search(text)
    if m:
        val = _parse_number_str(m.group(1), allow_thousands=False)
        if val is not None and val > 0:
            return (val * Decimal(10_000)).quantize(Decimal("0.01"))
    m = _SURFACE_M2_RE.search(text)
    if m:
        val = _parse_number_str(m.group(1))
        if val is not None and val >= Decimal("10"):
            return val.quantize(Decimal("0.01"))
    return None


_ROOMS_S_RE = re.compile(r"\bS\s*\+?\s*([0-6])\b", re.I)
_STUDIO_RE = re.compile(r"\b(?:studio|ستوديو)\b", re.I)
_AR_ROOMS_DUAL_RE = re.compile(r"(?:غرفتين|بيتين|2\s*غرف)")
_AR_ROOMS_NUM_RE = re.compile(r"(\d)\s*(?:غرف|بيوت)")


def _extract_rooms_code(text: str) -> str | None:
    m = _ROOMS_S_RE.search(text)
    if m:
        return f"S+{m.group(1)}"
    if _STUDIO_RE.search(text):
        return "S+0"
    if _AR_ROOMS_DUAL_RE.search(text):
        return "S+2"
    m = _AR_ROOMS_NUM_RE.search(text)
    if m:
        return f"S+{m.group(1)}"
    return None


_TX_SHORT_RENT_RE = re.compile(
    r"location\s+(?:estivale|vacances|courte\s+dur[eé]e)|par\s+(?:nuit|jour)|par\s+semaine|للكراء\s+الصيفي|كراء\s+صيفي|لليلة",
    re.I,
)
_TX_RENT_RE = re.compile(
    r"[àa]\s+louer|\blocation\b|\bloyer\b|\ba\s+louer\b|للكراء|كراء|للإيجار",
    re.I,
)
_TX_SALE_RE = re.compile(
    r"[àa]\s+vendre|\bvente\b|\ba\s+vendre\b|للبيع|بيع",
    re.I,
)


def _extract_transaction_type(text: str) -> str | None:
    if _TX_SHORT_RENT_RE.search(text):
        return "SHORT_RENT"
    if _TX_RENT_RE.search(text):
        return "RENT"
    if _TX_SALE_RE.search(text):
        return "SALE"
    return None


def _extract_property_type(text: str) -> str | None:
    low = text.lower()
    if re.search(r"terrain|ferme|lotissement|ارض|أرض|قطعة\s*ارض|قطعة\s*أرض|ضيعة", low):
        return "LAND_FARM"
    if re.search(r"bureau|plateau|ببيرو|مكتب|مكاتب", low):
        return "OFFICE"
    if re.search(
        r"local\s+commercial|fonds?\s+de\s+commerce|magasin|depot|d[eé]p[oô]t|محل|مستودع", low
    ):
        return "COMMERCIAL"
    if re.search(r"villa|maison|duplex|triplex|دار|فيلا|منزل", low):
        return "VILLA_HOUSE"
    if re.search(r"appartement|appart|studio|s\s*\+?\s*[0-6]|شقة|ستوديو", low):
        return "APARTMENT"
    return None


_INBOX_ONLY_RE = re.compile(
    r"\b(?:inbox|mp|en\s+mp|contact\s+mp|message\s+priv[eé]|messagerie)\b|خاص|عالخاص|على\s+الخاص",
    re.I,
)

NO_AGENCIES_PATTERNS = (
    r"agences?\s+immobili[eè]res?\s*(?:et\s+interm[eé]diaires?)?\s*[,;:\-]?\s*"
    r"(?:merci\s+de\s+vous\s+abstenir|s['’]?\s*abstenir)",
    r"interm[eé]diaires?\s*(?:et\s+agences?)?\s*[,;:\-]?\s*"
    r"(?:merci\s+de\s+vous\s+abstenir|s['’]?\s*abstenir)",
    r"sans\s+interm[eé]diaires?",
    r"location\s+directe\s+uniquement",
    r"vente\s+directe\s+uniquement",
    r"pas\s+d['’]?\s*agences?",
    r"samsara?\s+s['’]?\s*abstenir",
    r"بدون\s+وسيط",
    r"دون\s+وسيط",
    r"مباشرة\s+من\s+المالك",
)
_NO_AGENCIES_RE = re.compile("|".join(NO_AGENCIES_PATTERNS), re.I)


def has_no_agencies_clause(text: str) -> bool:
    return bool(_NO_AGENCIES_RE.search(text))


def strip_no_agencies_clauses(text: str) -> str:
    return _NO_AGENCIES_RE.sub(" ", text)


# Delegation/neighborhood -> (Governorate, Canonical Delegation)
_DELEGATION_ALIASES: list[tuple[str, str, str]] = [
    ("jardins de carthage", "Tunis", "Jardins de Carthage"),
    ("حدائق قرطاج", "Tunis", "Jardins de Carthage"),
    ("berges du lac 2", "Tunis", "Les Berges du Lac 2"),
    ("lac 2", "Tunis", "Les Berges du Lac 2"),
    ("berges du lac 1", "Tunis", "Les Berges du Lac 1"),
    ("lac 1", "Tunis", "Les Berges du Lac 1"),
    ("berges du lac", "Tunis", "Les Berges du Lac"),
    ("البحيرة", "Tunis", "Les Berges du Lac"),
    ("la marsa", "Tunis", "La Marsa"),
    ("marsa", "Tunis", "La Marsa"),
    ("المرسى", "Tunis", "La Marsa"),
    ("gammarth", "Tunis", "Gammarth"),
    ("قمرت", "Tunis", "Gammarth"),
    ("carthage", "Tunis", "Carthage"),
    ("قرطاج", "Tunis", "Carthage"),
    ("el manar", "Tunis", "El Manar"),
    ("المنار", "Tunis", "El Manar"),
    ("el menzah", "Tunis", "El Menzah"),
    ("المنزه", "Tunis", "El Menzah"),
    ("ain zaghouan", "Tunis", "Ain Zaghouan"),
    ("aïn zaghouan", "Tunis", "Ain Zaghouan"),
    ("عين زغوان", "Tunis", "Ain Zaghouan"),
    ("le bardo", "Tunis", "Le Bardo"),
    ("bardo", "Tunis", "Le Bardo"),
    ("باردو", "Tunis", "Le Bardo"),
    ("la goulette", "Tunis", "La Goulette"),
    ("حلق الوادي", "Tunis", "La Goulette"),
    ("ennasr", "Ariana", "Ennasr"),
    ("النصر", "Ariana", "Ennasr"),
    ("la soukra", "Ariana", "La Soukra"),
    ("soukra", "Ariana", "La Soukra"),
    ("سكرة", "Ariana", "La Soukra"),
    ("cité el wahat", "Tunis", "Cité El Wahat"),
    ("el ghazela", "Ariana", "El Ghazela"),
    ("ghazela", "Ariana", "El Ghazela"),
    ("chotrana", "Ariana", "Chotrana"),
    ("riadhel andalous", "Ariana", "Riadh El Andalous"),
    ("riadh el andalous", "Ariana", "Riadh El Andalous"),
    ("hammamet", "Nabeul", "Hammamet"),
    ("الحمامات", "Nabeul", "Hammamet"),
    ("kelibia", "Nabeul", "Kelibia"),
    ("kélibia", "Nabeul", "Kelibia"),
    ("قليبية", "Nabeul", "Kelibia"),
    ("mrezga", "Nabeul", "Mrezga"),
    ("korba", "Nabeul", "Korba"),
    ("sahloul", "Sousse", "Sahloul"),
    ("سهلول", "Sousse", "Sahloul"),
    ("kantaoui", "Sousse", "El Kantaoui"),
    ("القنطاوي", "Sousse", "El Kantaoui"),
    ("hammam sousse", "Sousse", "Hammam Sousse"),
    ("djerba", "Médenine", "Djerba"),
    ("جربة", "Médenine", "Djerba"),
    ("ezzahra", "Ben Arous", "Ezzahra"),
    ("radès", "Ben Arous", "Radès"),
    ("rades", "Ben Arous", "Radès"),
    ("mégrine", "Ben Arous", "Mégrine"),
    ("megrine", "Ben Arous", "Mégrine"),
    ("boumhel", "Ben Arous", "Boumhel"),
    ("mornag", "Ben Arous", "Mornag"),
    ("medina jedida", "Ben Arous", "Medina Jedida"),
]

_GOVERNORATE_ALIASES: list[tuple[str, str]] = [
    ("tunis", "Tunis"),
    ("تونس", "Tunis"),
    ("ariana", "Ariana"),
    ("أريانة", "Ariana"),
    ("اريانة", "Ariana"),
    ("ben arous", "Ben Arous"),
    ("بن عروس", "Ben Arous"),
    ("la manouba", "Manouba"),
    ("la mannouba", "Manouba"),
    ("mannouba", "Manouba"),
    ("manouba", "Manouba"),
    ("منوبة", "Manouba"),
    ("nabeul", "Nabeul"),
    ("نابل", "Nabeul"),
    ("zaghouan", "Zaghouan"),
    ("زغوان", "Zaghouan"),
    ("bizerte", "Bizerte"),
    ("بنزرت", "Bizerte"),
    ("béja", "Béja"),
    ("beja", "Béja"),
    ("باجة", "Béja"),
    ("jendouba", "Jendouba"),
    ("جندوبة", "Jendouba"),
    ("el kef", "Le Kef"),
    ("le kef", "Le Kef"),
    ("kef", "Le Kef"),
    ("الكاف", "Le Kef"),
    ("siliana", "Siliana"),
    ("سليانة", "Siliana"),
    ("sousse", "Sousse"),
    ("سوسة", "Sousse"),
    ("monastir", "Monastir"),
    ("المنستير", "Monastir"),
    ("mahdia", "Mahdia"),
    ("المهدية", "Mahdia"),
    ("sfax", "Sfax"),
    ("صفاقس", "Sfax"),
    ("kairouan", "Kairouan"),
    ("القيروان", "Kairouan"),
    ("kasserine", "Kasserine"),
    ("القصرين", "Kasserine"),
    ("sidi bouzid", "Sidi Bouzid"),
    ("سيدي بوزيد", "Sidi Bouzid"),
    ("gabès", "Gabès"),
    ("gabes", "Gabès"),
    ("قابس", "Gabès"),
    ("médenine", "Médenine"),
    ("medenine", "Médenine"),
    ("مدنين", "Médenine"),
    ("tataouine", "Tataouine"),
    ("تطاوين", "Tataouine"),
    ("gafsa", "Gafsa"),
    ("قفصة", "Gafsa"),
    ("tozeur", "Tozeur"),
    ("توزر", "Tozeur"),
    ("kébili", "Kébili"),
    ("kebili", "Kébili"),
    ("قبلي", "Kébili"),
]

_GOVERNORATE_CANONICAL_MAP: dict[str, str] = {
    **{canonical.lower(): canonical for _, canonical in _GOVERNORATE_ALIASES},
    **{alias.lower(): canonical for alias, canonical in _GOVERNORATE_ALIASES},
}


def normalize_governorate(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    key = re.sub(r"[\s\-_]+", " ", cleaned).lower()
    return _GOVERNORATE_CANONICAL_MAP.get(key, cleaned)


def extract_location(text: str) -> tuple[str | None, str | None]:
    low = text.lower()
    for alias, gov, deleg in _DELEGATION_ALIASES:
        if alias in low:
            return gov, deleg
    for alias, gov in _GOVERNORATE_ALIASES:
        if alias in low:
            return gov, None
    return None, None


def extract_unstructured_fields(raw_text: str) -> UnstructuredFields:
    text = normalize_digits(raw_text or "")
    gov, deleg = extract_location(text)
    phone = _extract_phone(text)
    inbox_only = phone is None and bool(_INBOX_ONLY_RE.search(text))
    attributes: dict[str, Any] = {}
    if re.search(r"titre\s+bleu|شهادة\s+ملكية", text, re.I):
        attributes["titre_bleu"] = True
    if re.search(r"ascenseur|مصعد", text, re.I):
        attributes["elevator"] = True
    if re.search(r"chauffage\s+central|تدفئة\s+مركزية", text, re.I):
        attributes["central_heating"] = True
    if re.search(r"climatis(?:eur|ation)|مكيف", text, re.I):
        attributes["air_conditioning"] = True
    if re.search(r"piscine|مسبح", text, re.I):
        attributes["pool"] = True
    return UnstructuredFields(
        transaction_type=_extract_transaction_type(text),
        property_type=_extract_property_type(text),
        governorate=gov,
        delegation=deleg,
        price_tnd=_extract_price_tnd(text),
        surface_m2=_extract_surface_m2(text),
        rooms_code=_extract_rooms_code(text),
        phone_e164=phone,
        inbox_only=inbox_only,
        no_agencies_declared=has_no_agencies_clause(text),
        attributes=attributes,
    )


def extract_with_llm_cache(
    session: Session,
    text: str,
    llm_extractor: LLMExtractorProtocol | None = None,
    *,
    extractor_version: str = EXTRACTOR_VERSION,
) -> dict[str, Any] | None:
    """Hash-cached LLM extraction hook so repeated text is never billed twice."""
    normalized = " ".join(normalize_digits(text).split()).strip()
    if not normalized:
        return None
    text_hash = hashlib.sha256(f"{extractor_version}:{normalized}".encode()).hexdigest()
    cached = session.get(LLMExtractionCache, text_hash)
    if cached is not None:
        return cached.extracted_payload
    if llm_extractor is None:
        return None
    payload = llm_extractor.extract(normalized)
    session.add(
        LLMExtractionCache(
            text_sha256=text_hash,
            extractor_version=extractor_version,
            extracted_payload=payload,
        )
    )
    session.flush()
    return payload
