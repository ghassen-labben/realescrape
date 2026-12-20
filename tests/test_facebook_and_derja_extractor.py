from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from realescrape.adapters import assert_not_gated_html
from realescrape.api import create_app
from realescrape.config import Settings
from realescrape.extract import extract_unstructured_fields, extract_with_llm_cache
from realescrape.fetch import SourceAccessGateError

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "text,expected_price",
    [
        ("Appartement S+2 à vendre La Marsa, prix 320 مليون", Decimal("320000.00")),
        ("S+2 La Soukra 320 malyoun légèrement négociable", Decimal("320000.00")),
        ("Villa Gammarth 1.2 مليون دينار", Decimal("1200000.00")),
        ("Villa Lac 2 prix 1 milliard 200", Decimal("1200000.00")),
        ("قطعة ارض للبيع المرسى الثمن 1250 ألف دينار", Decimal("1250000.00")),
        ("Loyer 1 100 DT/mois frais de syndic inclus (80 DT)", Decimal("1100.00")),
    ],
)
def test_derja_and_french_price_normalization(text: str, expected_price: Decimal) -> None:
    parsed = extract_unstructured_fields(text)
    assert parsed.price_tnd == expected_price


def test_arabic_digits_phone_and_inbox_only_detection() -> None:
    with_phone = extract_unstructured_fields("شقة للكراء النصر الهاتف: ٩٩ ٠٠٠ ٤٤٤")
    assert with_phone.phone_e164 == "+21699000444"
    assert with_phone.inbox_only is False
    assert with_phone.governorate == "Ariana"
    assert with_phone.delegation == "Ennasr"

    inbox_post = extract_unstructured_fields("S+2 à vendre Hammamet 260 malyoun. Contact خاص")
    assert inbox_post.phone_e164 is None
    assert inbox_post.inbox_only is True
    assert inbox_post.governorate == "Nabeul"
    assert inbox_post.delegation == "Hammamet"


def test_llm_extraction_cache_prevents_duplicate_calls(db_session: Session) -> None:
    calls = 0

    class FakeLLM:
        def extract(self, text: str) -> dict[str, object]:
            nonlocal calls
            calls += 1
            return {"price_tnd": 320000, "summary": text[:20]}

    llm = FakeLLM()
    first = extract_with_llm_cache(db_session, "S+2  La   Marsa 320 malyoun", llm)
    second = extract_with_llm_cache(db_session, "S+2 La Marsa 320 malyoun", llm)
    assert first == second
    assert calls == 1


def test_fb_login_wall_html_raises_access_gate() -> None:
    html = (FIXTURES_DIR / "fb_login_wall.html").read_text(encoding="utf-8")
    with pytest.raises(SourceAccessGateError):
        assert_not_gated_html(html, "https://www.facebook.com/groups/tunis/")


def test_facebook_clip_and_webhook_api_intake(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    clip_resp = client.post(
        "/api/v1/intake/social-clip",
        json={
            "source": "fb_group",
            "post_url": "https://www.facebook.com/groups/pap.tunisie/posts/101",
            "raw_text": "S+2 à vendre à La Marsa 115 m²\nPrix: 340 مليون\nالهاتف: 21 000 222",
            "seller_handle": "fb_owner_1",
            "seller_name": "Sami Owner",
            "group_name": "Vente Immo Tunisie",
        },
    )
    assert clip_resp.status_code == 200
    clip_data = clip_resp.json()
    assert clip_data["lead"]["status"] == "PUBLISHED"
    assert clip_data["lead"]["price_tnd"] == "340000.00"
    assert clip_data["lead"]["contact_phone_e164"] == "+21621000222"
    assert clip_data["lead"]["governorate"] == "Tunis"
    assert clip_data["lead"]["delegation"] == "La Marsa"

    hook_resp = client.post(
        "/api/v1/intake/facebook-webhook",
        json={
            "lead_id": "wh_001",
            "message": "S+1 à louer Ennasr 1200 DT/mois",
            "phone": "22 000 555",
            "sender_id": "wa_sender_1",
            "full_name": "Mouna",
            "transaction_type": "RENT",
            "property_type": "APARTMENT",
            "governorate": "Ariana",
            "delegation": "Ennasr",
            "rooms_code": "S+1",
            "price_tnd": "1200",
        },
    )
    assert hook_resp.status_code == 200
    assert hook_resp.json()["lead"]["status"] == "PUBLISHED"
    assert hook_resp.json()["lead"]["contact_phone_e164"] == "+21622000555"


def test_bulk_social_clip_intake_endpoint(sqlite_session_factory: sessionmaker[Session]) -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    resp = client.post(
        "/api/v1/intake/social-clip/bulk",
        json={
            "clips": [
                {
                    "source": "fb_marketplace",
                    "raw_text": "S+2 à vendre La Marsa 110 m², 310 malyoun, Tél 21 333 444",
                    "seller_handle": "fb_mkt_owner_1",
                    "seller_name": "Karim",
                },
                {
                    "source": "fb_group",
                    "raw_text": (
                        "Notre agence immobilière vous propose un S+3 à Ennasr 450 malyoun "
                        "frais de visite 30 DT, commission 2%, Tél 29 888 777"
                    ),
                    "seller_handle": "fb_pro_agency_1",
                    "seller_name": "Agence Immo Prestige",
                    "group_name": "Immo Grand Tunis",
                },
                {
                    "source": "fb_marketplace",
                    "raw_text": "Appartement S+1 à louer Sousse 950 DT/mois inbox SVP",
                    "seller_handle": "fb_mkt_owner_2",
                },
            ]
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["published"] == 2
    assert body["suppressed_pro_or_samsar"] == 1
    assert body["suppressed_dnc"] == 0
    assert body["quarantined"] == 0
    assert len(body["items"]) == 3
    assert body["items"][0]["lead"]["price_tnd"] == "310000.00"
    assert body["items"][1]["lead"]["status"] == "SUPPRESSED_PRO"
    assert body["items"][2]["lead"]["contact_mode"] == "INBOX_ONLY"


def test_normalize_governorate_aliases_and_candidate() -> None:
    from datetime import UTC, datetime

    from realescrape.adapters.base import CandidateListing
    from realescrape.extract import normalize_governorate
    from realescrape.normalize import normalize_candidate

    assert normalize_governorate("La Manouba") == "Manouba"
    assert normalize_governorate("la-mannouba") == "Manouba"
    assert normalize_governorate("manouba") == "Manouba"
    assert normalize_governorate("منوبة") == "Manouba"
    assert normalize_governorate("Kef") == "Le Kef"
    assert normalize_governorate("El Kef") == "Le Kef"
    assert normalize_governorate("Beja") == "Béja"
    assert normalize_governorate("Gabes") == "Gabès"
    assert normalize_governorate("Medenine") == "Médenine"
    assert normalize_governorate("Kebili") == "Kébili"
    assert normalize_governorate("  ") is None
    assert normalize_governorate(None) is None

    candidate = CandidateListing(
        source="tayara",
        external_id="gov_norm_1",
        adapter_version="v1",
        source_url="https://www.tayara.tn/item/gov_norm_1/",
        title="Appartement S+2",
        description="Bel appartement",
        governorate="La Manouba",
        fetched_at=datetime.now(UTC),
    )
    normalized = normalize_candidate(candidate)
    assert normalized.governorate == "Manouba"
