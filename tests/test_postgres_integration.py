from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from realescrape.config import get_settings
from realescrape.db import create_db_engine, create_session_factory
from realescrape.extract import unsigned_to_signed_int64
from realescrape.fetch import store_raw_artifact
from realescrape.frontier import enqueue_job, lease_ready_jobs
from realescrape.pipeline import process_listing_artifact

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture()
def pg_engine():
    engine = create_db_engine(get_settings().database_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL 16 unavailable: {exc}")
    yield engine
    engine.dispose()


def test_postgres_gin_index_skip_locked_and_phash_dedup(pg_engine) -> None:
    session_factory = create_session_factory(pg_engine)

    # 1. Verify Alembic GIN index exists in pg_indexes
    with pg_engine.connect() as conn:
        gin_idx = conn.execute(
            text(
                """
                SELECT indexdef FROM pg_indexes
                WHERE tablename = 'canonical_properties'
                  AND indexname = 'idx_canonical_properties_attributes_gin'
                """
            )
        ).scalar()
        assert gin_idx is not None
        assert "USING gin" in gin_idx

    # 2. Verify concurrent SKIP LOCKED leasing yields disjoint jobs
    src = f"pg_test_{uuid.uuid4().hex[:8]}"
    with session_factory() as s:
        enqueue_job(s, source=src, job_type="INDEX_POLL", dedup_key=f"{src}:1", priority=1)
        s.commit()

    # Wait: use two distinct sources so per-source rate gate allows simultaneous claims
    src_a = f"pg_a_{uuid.uuid4().hex[:8]}"
    src_b = f"pg_b_{uuid.uuid4().hex[:8]}"
    with session_factory() as s:
        enqueue_job(s, source=src_a, job_type="INDEX_POLL", dedup_key=f"{src_a}:1", priority=1)
        enqueue_job(s, source=src_b, job_type="INDEX_POLL", dedup_key=f"{src_b}:1", priority=1)
        s.commit()

    with session_factory() as s1, session_factory() as s2:
        j1 = lease_ready_jobs(s1, worker_id="pg_w1", limit=1)
        j2 = lease_ready_jobs(s2, worker_id="pg_w2", limit=1)
        ids_1 = {j.id for j in j1}
        ids_2 = {j.id for j in j2}
        assert len(ids_1) == 1
        assert len(ids_2) == 1
        assert ids_1.isdisjoint(ids_2)
        s1.rollback()
        s2.rollback()

    # 3. Verify 64-bit signed pHash dedup via PostgreSQL bit_count()
    high_bit_hash = unsigned_to_signed_int64(0xF0F0_AA55_1234_5678)
    near_hash = unsigned_to_signed_int64(0xF0F0_AA55_1234_5679)  # Hamming distance = 1
    unique_suffix = uuid.uuid4().hex[:6]
    t0 = datetime.now(UTC) - timedelta(hours=1)
    t1 = datetime.now(UTC)

    with session_factory() as s:
        art1 = store_raw_artifact(
            s,
            source="fb_marketplace",
            job_type="CLIP_PARSE",
            body=json.dumps(
                {
                    "source": "fb_marketplace",
                    "external_id": f"fb_pg_{unique_suffix}",
                    "post_url": f"https://www.facebook.com/marketplace/item/{unique_suffix}",
                    "raw_text": "S+2 à vendre La Marsa 115 m²\nPrix: 350 مليون\nTél 28 111 222",
                    "seller_handle": f"pg_seller_{unique_suffix}",
                    "image_phashes": [high_bit_hash],
                }
            ).encode("utf-8"),
            content_type="application/json",
            fetch_mode="ASSISTED_CLIP",
            fetched_at=t0,
        )
        r1 = process_listing_artifact(s, art1)

        art2 = store_raw_artifact(
            s,
            source="fb_group",
            job_type="CLIP_PARSE",
            body=json.dumps(
                {
                    "source": "fb_group",
                    "external_id": f"fbg_pg_{unique_suffix}",
                    "post_url": f"https://www.facebook.com/groups/immo/{unique_suffix}",
                    "raw_text": "Appartement S+2 La Marsa 325 malyoun (sans numéro inbox)",
                    "seller_handle": f"pg_other_{unique_suffix}",
                    "image_phashes": [near_hash],
                }
            ).encode("utf-8"),
            content_type="application/json",
            fetch_mode="ASSISTED_CLIP",
            fetched_at=t1,
        )
        r2 = process_listing_artifact(s, art2)

        assert r2.canonical_property.id == r1.canonical_property.id
        assert r2.merged_cross_portal is True
        assert "PRICE_DROP" in r2.events_emitted
        assert r2.canonical_property.price_tnd == Decimal("325000.00")
        assert sorted(r2.canonical_property.sources_seen) == ["fb_group", "fb_marketplace"]
        s.rollback()
        # Clean up test jobs
        s.execute(
            text("DELETE FROM crawl_jobs WHERE source IN (:a, :b, :c)"),
            {"a": src, "b": src_a, "c": src_b},
        )
        s.execute(
            text("DELETE FROM source_states WHERE source IN (:a, :b, :c)"),
            {"a": src, "b": src_a, "c": src_b},
        )
        s.commit()


def test_postgres_leads_api_jsonb_feature_and_facets(pg_engine) -> None:
    from fastapi.testclient import TestClient

    from realescrape.api import create_app
    from realescrape.config import Settings

    session_factory = create_session_factory(pg_engine)
    app = create_app(
        settings=Settings(database_url=get_settings().database_url),
        session_factory=session_factory,
    )
    client = TestClient(app)

    unique_suffix = uuid.uuid4().hex[:6]
    marker = f"PGVERIFY{unique_suffix}"
    t0 = datetime.now(UTC) - timedelta(hours=2)
    t1 = datetime.now(UTC) - timedelta(minutes=30)

    created_prop_id = None
    created_adv_id = None
    created_artifact_ids: list[str] = []

    try:
        with session_factory() as s:
            art1 = store_raw_artifact(
                s,
                source="fb_marketplace",
                job_type="CLIP_PARSE",
                body=json.dumps(
                    {
                        "source": "fb_marketplace",
                        "external_id": f"fb_api_{unique_suffix}",
                        "post_url": f"https://www.facebook.com/marketplace/item/api_{unique_suffix}",
                        "raw_text": (
                            f"S+2 à vendre La Marsa 115 m² {marker} Titre bleu\n"
                            "Prix: 350 مليون\nTél 28 111 333"
                        ),
                        "seller_handle": f"pg_api_seller_{unique_suffix}",
                    }
                ).encode("utf-8"),
                content_type="application/json",
                fetch_mode="ASSISTED_CLIP",
                fetched_at=t0,
            )
            r1 = process_listing_artifact(s, art1)
            created_artifact_ids.append(str(art1.id))
            created_prop_id = r1.canonical_property.id
            created_adv_id = r1.advertiser.id

            art2 = store_raw_artifact(
                s,
                source="fb_marketplace",
                job_type="CLIP_PARSE",
                body=json.dumps(
                    {
                        "source": "fb_marketplace",
                        "external_id": f"fb_api_{unique_suffix}",
                        "post_url": f"https://www.facebook.com/marketplace/item/api_{unique_suffix}",
                        "raw_text": (
                            f"S+2 à vendre La Marsa 115 m² {marker} Titre bleu\n"
                            "Prix: 325 malyoun\nTél 28 111 333"
                        ),
                        "seller_handle": f"pg_api_seller_{unique_suffix}",
                    }
                ).encode("utf-8"),
                content_type="application/json",
                fetch_mode="ASSISTED_CLIP",
                fetched_at=t1,
            )
            process_listing_artifact(s, art2)
            created_artifact_ids.append(str(art2.id))
            s.commit()

        res = client.get(
            "/api/v1/leads",
            params={
                "q": marker,
                "feature": "titre_bleu",
                "source": "fb_marketplace",
                "rooms_code": "S 2",
                "sort": "price_drop_desc",
                "first_seen_after": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["total"] == 1
        assert body["items"][0]["id"] == str(created_prop_id)
        assert body["items"][0]["last_price_drop_tnd"] == "25000.00"

        facets = client.get("/api/v1/leads/facets")
        assert facets.status_code == 200
        assert facets.json()["total_published"] >= 1

        detail = client.get(f"/api/v1/leads/{created_prop_id}")
        assert detail.status_code == 200
        assert detail.json()["id"] == str(created_prop_id)
    finally:
        with session_factory() as s:
            if created_prop_id is not None:
                s.execute(
                    text("DELETE FROM canonical_properties WHERE id = :pid"),
                    {"pid": created_prop_id},
                )
            if created_adv_id is not None:
                s.execute(
                    text("DELETE FROM advertisers WHERE id = :aid"),
                    {"aid": created_adv_id},
                )
            for aid in created_artifact_ids:
                s.execute(
                    text("DELETE FROM raw_artifacts WHERE id = :id"),
                    {"id": uuid.UUID(aid)},
                )
            s.commit()
