from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session

from realescrape.fetch import read_artifact_bytes, store_raw_artifact
from realescrape.pipeline import process_listing_artifact, process_tayara_index_artifact

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_tayara_index_watermark_and_skip_shops(db_session: Session) -> None:
    index_bytes = (FIXTURES_DIR / "tayara_index.html").read_bytes()
    artifact = store_raw_artifact(
        db_session,
        source="tayara",
        job_type="INDEX_POLL",
        body=index_bytes,
        content_type="text/html",
        fetch_mode="HTTP_EMBEDDED_JSON",
        requested_url="https://www.tayara.tn/listing/c/immobilier/?page=1",
        final_url="https://www.tayara.tn/listing/c/immobilier/?page=1",
        http_status=200,
    )
    assert read_artifact_bytes(artifact) == index_bytes

    # Pre-seed watermark at card #3 so card #4 is skipped via early exit
    from realescrape.frontier import ensure_source_state

    state = ensure_source_state(db_session, "tayara")
    state.latest_watermark_external_id = "6b27c128d9a026896d95c003"
    db_session.flush()

    res = process_tayara_index_artifact(db_session, artifact)
    assert res.cards_seen == 4
    assert res.watermark_hit is True
    assert res.skipped_shops == 1  # card #2 isShop=True
    assert res.detail_jobs_queued == 1
    assert res.queued_external_ids == ["6b27c128d9a026896d95c001"]
    assert state.latest_watermark_external_id == "6b27c128d9a026896d95c001"


def test_tayara_detail_rescues_dummy_surface_and_arabic_empty_fields(db_session: Session) -> None:
    owner_bytes = (FIXTURES_DIR / "tayara_detail_owner.html").read_bytes()
    art_owner = store_raw_artifact(
        db_session,
        source="tayara",
        job_type="DETAIL_FETCH",
        body=owner_bytes,
        content_type="text/html",
        fetch_mode="HTTP_EMBEDDED_JSON",
        requested_url="https://www.tayara.tn/item/appartements/tunis/la-marsa/apt/6b27c128d9a026896d95c001/",
        final_url="https://www.tayara.tn/item/appartements/tunis/la-marsa/apt/6b27c128d9a026896d95c001/",
        http_status=200,
    )
    res_owner = process_listing_artifact(db_session, art_owner)
    prop = res_owner.canonical_property
    assert prop.status == "PUBLISHED"
    assert prop.surface_m2 == Decimal("115.00")  # rescued from dummy "1"
    assert prop.rooms_code == "S+2"
    assert prop.price_tnd == Decimal("320000.00")
    assert prop.contact_phone_e164 == "+21620000111"
    assert prop.no_agencies_declared is True
    assert res_owner.advertiser.classification == "PARTICULIER"

    # Replay same artifact deterministically -> no duplicate NEW_OWNER_LEAD
    replay = process_listing_artifact(db_session, art_owner)
    assert replay.canonical_property.id == prop.id
    assert replay.events_emitted == []

    # Arabic detail with price=0, empty location, Eastern Arabic phone digits
    ar_bytes = (FIXTURES_DIR / "tayara_detail_dummy_ar.html").read_bytes()
    art_ar = store_raw_artifact(
        db_session,
        source="tayara",
        job_type="DETAIL_FETCH",
        body=ar_bytes,
        content_type="text/html",
        fetch_mode="HTTP_EMBEDDED_JSON",
        requested_url="https://www.tayara.tn/item/terrains-et-fermes/land/6b27c128d9a026896d95c003/",
        final_url="https://www.tayara.tn/item/terrains-et-fermes/land/6b27c128d9a026896d95c003/",
        http_status=200,
    )
    res_ar = process_listing_artifact(db_session, art_ar)
    ar_prop = res_ar.canonical_property
    assert ar_prop.status == "PUBLISHED"
    assert ar_prop.governorate == "Tunis"
    assert ar_prop.delegation == "La Marsa"
    assert ar_prop.price_tnd == Decimal("1250000.00")
    assert ar_prop.surface_m2 == Decimal("1032.00")
    assert ar_prop.contact_phone_e164 == "+21699000444"
    assert ar_prop.attributes.get("titre_bleu") is True
