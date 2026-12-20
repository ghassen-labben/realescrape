from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from realescrape.api import create_app
from realescrape.config import Settings
from realescrape.fetch import store_raw_artifact
from realescrape.frontier import (
    enqueue_job,
    handle_transient_failure,
    lease_ready_jobs,
    recover_expired_leases,
)
from realescrape.pipeline import process_listing_artifact


def test_lease_expiry_recovery_and_duplicate_delivery(db_session: Session) -> None:
    t0 = datetime.now(UTC)
    j1 = enqueue_job(
        db_session,
        source="tayara",
        job_type="INDEX_POLL",
        dedup_key="tayara:poll:dup",
        target_url="https://www.tayara.tn/listing/c/immobilier/",
        next_eligible_at=t0,
        max_attempts=3,
    )
    assert j1 is not None
    # Duplicate enqueue returns None
    assert (
        enqueue_job(
            db_session,
            source="tayara",
            job_type="INDEX_POLL",
            dedup_key="tayara:poll:dup",
            target_url="https://www.tayara.tn/listing/c/immobilier/",
        )
        is None
    )

    leased = lease_ready_jobs(db_session, worker_id="w1", limit=1, lease_seconds=30, now=t0)
    assert len(leased) == 1
    assert leased[0].attempt_count == 1

    # Recover after lease expiry
    recovered = recover_expired_leases(db_session, now=t0 + timedelta(seconds=60))
    assert recovered == 1
    assert j1.status == "READY"

    leased2 = lease_ready_jobs(
        db_session, worker_id="w2", limit=1, lease_seconds=30, now=t0 + timedelta(seconds=61)
    )
    assert len(leased2) == 1
    assert leased2[0].attempt_count == 2

    # Transient failure backoff -> eventually DEAD_LETTER
    handle_transient_failure(
        db_session, leased2[0], "502 Bad Gateway", now=t0 + timedelta(seconds=61)
    )
    assert leased2[0].status == "READY"
    leased3 = lease_ready_jobs(
        db_session, worker_id="w3", limit=1, lease_seconds=30, now=t0 + timedelta(seconds=300)
    )
    assert len(leased3) == 1
    handle_transient_failure(
        db_session, leased3[0], "503 Unavailable", now=t0 + timedelta(seconds=300)
    )
    assert leased3[0].status == "DEAD_LETTER"


def test_late_stale_job_cannot_overwrite_newer_price(db_session: Session) -> None:
    newer_ts = datetime.now(UTC)
    older_ts = newer_ts - timedelta(hours=3)

    art_new = store_raw_artifact(
        db_session,
        source="fb_marketplace",
        job_type="CLIP_PARSE",
        body=json.dumps(
            {
                "source": "fb_marketplace",
                "external_id": "fb_order_1",
                "raw_text": "S+2 à vendre La Marsa 300 malyoun Tél 20 000 777",
            }
        ).encode("utf-8"),
        content_type="application/json",
        fetch_mode="ASSISTED_CLIP",
        fetched_at=newer_ts,
    )
    res_new = process_listing_artifact(db_session, art_new)
    assert res_new.canonical_property.price_tnd == Decimal("300000.00")

    art_old = store_raw_artifact(
        db_session,
        source="fb_marketplace",
        job_type="CLIP_PARSE",
        body=json.dumps(
            {
                "source": "fb_marketplace",
                "external_id": "fb_order_1",
                "raw_text": "S+2 à vendre La Marsa 350 malyoun Tél 20 000 777",
            }
        ).encode("utf-8"),
        content_type="application/json",
        fetch_mode="ASSISTED_CLIP",
        fetched_at=older_ts,
    )
    res_old = process_listing_artifact(db_session, art_old)
    assert res_old.stale_skipped is True
    assert res_old.canonical_property.price_tnd == Decimal("300000.00")


def test_inpdp_dnc_suppression_outlier_quarantine_and_metrics(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    good = client.post(
        "/api/v1/intake/social-clip",
        json={
            "source": "fb_group",
            "external_id": "g_good",
            "post_url": "https://www.facebook.com/groups/immo/g_good",
            "raw_text": "S+2 à vendre La Marsa 290 malyoun Tél 23 000 444",
            "seller_handle": "owner_dnc_1",
        },
    )
    assert good.json()["lead"]["status"] == "PUBLISHED"

    # Sale apartment price outlier (<10,000 TND) -> QUARANTINED
    outlier = client.post(
        "/api/v1/intake/social-clip",
        json={
            "source": "fb_group",
            "external_id": "g_outlier",
            "post_url": "https://www.facebook.com/groups/immo/g_outlier",
            "raw_text": "Appartement S+2 à vendre La Marsa 500 DT Tél 23 000 555",
        },
    )
    assert outlier.json()["lead"]["status"] == "QUARANTINED"

    # Global INPDP opt-out removes lead from /leads across all tenants
    dnc = client.post(
        "/api/v1/compliance/dnc",
        json={"identity_type": "PHONE_E164", "identity_value": "23 000 444"},
    )
    assert dnc.status_code == 200
    assert dnc.json()["suppressed_properties"] == 1
    assert client.get("/api/v1/leads").json()["count"] == 0

    m = client.get("/api/v1/metrics").json()
    assert m["suppressed_dnc_count"] == 1
    assert m["quarantined_count"] == 1
    assert m["published_particulier_leads"] == 0

    # Source kill switch endpoints
    p = client.post("/api/v1/sources/tayara/pause", json={"reason": "maintenance"})
    assert p.json()["enabled"] is False
    r = client.post("/api/v1/sources/tayara/resume")
    assert r.json()["enabled"] is True
