from __future__ import annotations

import base64
import io
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy.orm import Session, sessionmaker

from realescrape.api import create_app
from realescrape.config import Settings
from realescrape.extract import compute_dhash_int64, hamming_distance_int64
from realescrape.fetch import store_raw_artifact
from realescrape.pipeline import process_listing_artifact

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _make_sample_image_bytes(shift: int = 0) -> bytes:
    img = Image.new("RGB", (64, 64), color=(240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle([8 + shift, 10, 40 + shift, 50], fill=(30, 60, 180))
    draw.ellipse([30, 20, 58, 56], fill=(220, 120, 40))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_disguised_tayara_samsar_is_suppressed(db_session: Session) -> None:
    samsar_bytes = (FIXTURES_DIR / "tayara_detail_samsar.html").read_bytes()
    art = store_raw_artifact(
        db_session,
        source="tayara",
        job_type="DETAIL_FETCH",
        body=samsar_bytes,
        content_type="text/html",
        fetch_mode="HTTP_EMBEDDED_JSON",
        requested_url="https://www.tayara.tn/item/appartements/ariana/ennasr/s3/6b27c128d9a026896d95c099/",
        final_url="https://www.tayara.tn/item/appartements/ariana/ennasr/s3/6b27c128d9a026896d95c099/",
        http_status=200,
    )
    res = process_listing_artifact(db_session, art)
    assert res.advertiser.classification == "PRO_OR_SAMSAR"
    assert res.canonical_property.status == "SUPPRESSED_PRO"


def test_inbox_only_fb_group_samsar_caught_by_handle_velocity(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    posts = [
        ("p1", "S+2 à vendre La Marsa 310 malyoun. Contact inbox"),
        ("p2", "S+3 à vendre Ennasr 410 malyoun. Contact MP"),
        ("p3", "Villa à vendre Hammamet 680 malyoun. Contact خاص"),
        ("p4", "S+1 à vendre Sahloul 210 malyoun. Contact inbox"),
    ]
    last_resp = None
    for ext_id, text in posts:
        last_resp = client.post(
            "/api/v1/intake/social-clip",
            json={
                "source": "fb_group",
                "external_id": ext_id,
                "post_url": f"https://www.facebook.com/groups/immo/{ext_id}",
                "raw_text": text,
                "seller_handle": "handle_samsar_inbox_99",
                "seller_name": "Youssef",
            },
        )
        assert last_resp.status_code == 200

    assert last_resp is not None
    assert last_resp.json()["lead"]["advertiser_classification"] == "PRO_OR_SAMSAR"
    assert last_resp.json()["lead"]["status"] == "SUPPRESSED_PRO"
    # None of this samsar's earlier posts should leak in /leads
    leads = client.get("/api/v1/leads").json()
    assert leads["count"] == 0


def test_crowdsourced_samsar_flags_suppress_advertiser(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/intake/social-clip",
        json={
            "source": "fb_marketplace",
            "external_id": "mkt_1",
            "post_url": "https://www.facebook.com/marketplace/item/1",
            "raw_text": "S+2 à vendre La Soukra 280 malyoun Tél 24 000 888",
            "seller_handle": "sneaky_broker",
        },
    )
    adv_id = resp.json()["lead"]["advertiser_id"]
    assert client.get("/api/v1/leads").json()["count"] == 1

    f1 = client.post(f"/api/v1/advertisers/{adv_id}/flag-samsar", json={"agency_id": "ag_1"})
    assert f1.json()["classification"] == "PARTICULIER"  # 1 flag = 0.35 < 0.60
    f2 = client.post(f"/api/v1/advertisers/{adv_id}/flag-samsar", json={"agency_id": "ag_2"})
    assert f2.json()["classification"] == "PRO_OR_SAMSAR"  # 2 flags = 0.65 >= 0.60
    assert client.get("/api/v1/leads").json()["count"] == 0


def test_cross_portal_phash_dedup_emits_price_drop(db_session: Session) -> None:
    img_a = _make_sample_image_bytes(shift=0)
    img_b = _make_sample_image_bytes(shift=1)
    h_a = compute_dhash_int64(img_a)
    h_b = compute_dhash_int64(img_b)
    assert hamming_distance_int64(h_a, h_b) <= 5

    t0 = datetime.now(UTC) - timedelta(hours=2)
    t1 = datetime.now(UTC)

    fb_clip = {
        "source": "fb_marketplace",
        "external_id": "fb_apt_77",
        "post_url": "https://www.facebook.com/marketplace/item/77",
        "raw_text": "S+2 à vendre La Marsa 115 m²\nPrix 340 مليون\nTél: 20 000 111",
        "seller_handle": "karim_fb",
        "images_base64": [base64.b64encode(img_a).decode("ascii")],
    }
    art_fb = store_raw_artifact(
        db_session,
        source="fb_marketplace",
        job_type="CLIP_PARSE",
        body=json.dumps(fb_clip, ensure_ascii=False).encode("utf-8"),
        content_type="application/json",
        fetch_mode="ASSISTED_CLIP",
        fetched_at=t0,
    )
    res_fb = process_listing_artifact(db_session, art_fb)
    assert res_fb.canonical_property.price_tnd == Decimal("340000.00")
    assert res_fb.events_emitted == ["NEW_OWNER_LEAD"]

    tayara_bytes = (FIXTURES_DIR / "tayara_detail_owner.html").read_bytes()
    art_tayara = store_raw_artifact(
        db_session,
        source="tayara",
        job_type="DETAIL_FETCH",
        body=tayara_bytes,
        content_type="text/html",
        fetch_mode="HTTP_EMBEDDED_JSON",
        requested_url="https://www.tayara.tn/item/appartements/tunis/la-marsa/apt/6b27c128d9a026896d95c001/",
        final_url="https://www.tayara.tn/item/appartements/tunis/la-marsa/apt/6b27c128d9a026896d95c001/",
        http_status=200,
        fetched_at=t1,
    )
    res_tayara = process_listing_artifact(db_session, art_tayara)
    assert res_tayara.canonical_property.id == res_fb.canonical_property.id
    assert res_tayara.merged_cross_portal is True
    assert "PRICE_DROP" in res_tayara.events_emitted
    assert res_tayara.canonical_property.price_tnd == Decimal("320000.00")
    assert res_tayara.canonical_property.last_price_drop_tnd == Decimal("20000.00")
    assert sorted(res_tayara.canonical_property.sources_seen) == ["fb_marketplace", "tayara"]
