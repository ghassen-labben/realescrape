from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from realescrape.adapters import (
    ALL_PORTAL_SOURCES,
    MUBAWAB_INDEX_URLS,
    AfariatAdapter,
    MenziliAdapter,
    MubawabAdapter,
    TunisieAnnonceAdapter,
)
from realescrape.api import create_app
from realescrape.config import Settings
from realescrape.db.models import SourceState
from realescrape.extract import normalize_tn_phone
from realescrape.fetch import HttpFetcher, store_raw_artifact
from realescrape.frontier import enqueue_job, lease_ready_jobs
from realescrape.pipeline import process_listing_artifact, process_portal_index_artifact
from realescrape.worker import PortalPollerWorker

FIXTURES_DIR = Path(__file__).parent / "fixtures"

_TA_INDEX_STR = """<!doctype html>
<html><body><table>
<tr class="Tableau1">
  <td></td><td>La Marsa</td><td></td><td>Vente</td><td></td><td>Appart. 3 pièc</td>
  <td></td><td>
    <a href="Details_Annonces_Immobilier.asp?cod_ann=3485091&titre=Bel appartement">
      Bel appartement
    </a>
  </td>
  <td></td><td>310 000</td><td></td><td>22/12/2026</td><td></td>
</tr>
</table></body></html>"""

_TA_DETAIL_STR = """<!doctype html>
<html><head><title>Bel appartement - Tunisie Annonce</title></head><body><table>
<tr><td class="da_entete" colspan="4">Bel appartement S+2 La Marsa</td></tr>
<tr>
  <td>Catégorie</td>
  <td class="da_field_text" colspan="3">Offres&gt;Vente&gt;Appart. 3 pièces</td>
</tr>
<tr>
  <td>Localisation</td>
  <td class="da_field_text" colspan="3">Tunisie&gt;Tunis&gt;La Marsa&gt;Marsa Ville</td>
</tr>
<tr><td>Surface</td><td class="da_field_text" colspan="3">115&nbsp;m²</td></tr>
<tr><td>Prix</td><td class="da_field_text" colspan="3">310 000&nbsp;Dinar Tunisien (TND)</td></tr>
<tr>
  <td>Texte</td>
  <td class="da_field_text" colspan="3">Appartement lumineux proche mer, titre bleu.</td>
</tr>
<tr><td>Insérée le</td><td class="da_field_text">22/12/2026</td></tr>
<tr>
  <td>Contact : Particulier</td>
  <td><li class="phone">Tél :<span class="da_contact_value">+216+216 25 682 682</span></li></td>
</tr>
</table>
<img src="/upload2/202612/tunisie-annonce.com/photos/sample_1.jpg">
</body></html>"""


def test_double_216_phone_normalization() -> None:
    assert normalize_tn_phone("+216+216 25 682 682") == "+21625682682"
    assert normalize_tn_phone("21621625682682") == "+21625682682"
    assert normalize_tn_phone("00216 25 682 682") == "+21625682682"


def test_mubawab_robots_and_parsing(db_session: Session) -> None:
    from urllib.parse import urlparse

    adapter = MubawabAdapter()
    assert all(":" not in urlparse(u).path for u in MUBAWAB_INDEX_URLS)
    for page in range(1, len(MUBAWAB_INDEX_URLS) + 1):
        url = adapter.build_index_url(page)
        assert url is not None and ":" not in urlparse(url).path
    assert adapter.build_index_url(len(MUBAWAB_INDEX_URLS) + 1) is None

    idx_art = store_raw_artifact(
        db_session,
        source="mubawab",
        job_type="INDEX_POLL",
        body=(FIXTURES_DIR / "mubawab_index.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_EMBEDDED_JSON",
        requested_url=MUBAWAB_INDEX_URLS[0],
        final_url=MUBAWAB_INDEX_URLS[0],
    )
    cards = adapter.parse_index(idx_art)
    assert len(cards) == 3
    assert cards[0].is_promoted is True
    assert cards[0].is_shop is True
    assert cards[1].external_id == "8378236"
    assert cards[1].is_promoted is False
    assert cards[1].listed_price_tnd is None

    # Promoted card MUST NOT become the page-1 watermark
    idx_res = process_portal_index_artifact(db_session, idx_art, adapter=adapter, max_pages=1)
    state = db_session.get(SourceState, "mubawab")
    assert state is not None
    assert state.latest_watermark_external_id == "8378236"
    assert idx_res.skipped_shops == 1
    assert idx_res.detail_jobs_queued == 2

    owner_art = store_raw_artifact(
        db_session,
        source="mubawab",
        job_type="DETAIL_FETCH",
        body=(FIXTURES_DIR / "mubawab_detail_owner.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_EMBEDDED_JSON",
        final_url="https://www.mubawab.tn/fr/a/8378236/villa-a-vendre",
    )
    owner_res = process_listing_artifact(db_session, owner_art)
    assert owner_res.canonical_property.status == "PUBLISHED"
    assert owner_res.canonical_property.property_type == "VILLA_HOUSE"
    assert owner_res.canonical_property.transaction_type == "SALE"
    assert owner_res.canonical_property.price_tnd == Decimal("300000.00")
    assert owner_res.canonical_property.surface_m2 == Decimal("280.00")
    assert owner_res.canonical_property.rooms_code == "S+3"
    assert owner_res.canonical_property.contact_phone_e164 == "+21622111444"
    assert owner_res.canonical_property.governorate == "Sfax"

    agency_art = store_raw_artifact(
        db_session,
        source="mubawab",
        job_type="DETAIL_FETCH",
        body=(FIXTURES_DIR / "mubawab_detail_agency.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_EMBEDDED_JSON",
        final_url="https://www.mubawab.tn/fr/a/9999001/villa-agence",
    )
    agency_res = process_listing_artifact(db_session, agency_art)
    assert agency_res.advertiser.classification == "PRO_OR_SAMSAR"
    assert agency_res.canonical_property.status == "SUPPRESSED_PRO"


def test_menzili_robots_and_parsing(db_session: Session) -> None:
    adapter = MenziliAdapter()
    p1 = adapter.build_index_url(1)
    p2 = adapter.build_index_url(2)
    assert p1 == "https://www.menzili.tn/annonces"
    assert p2 == "https://www.menzili.tn/annonces?page=2"
    assert "transaction=" not in p2 and "typeBien=" not in p2

    idx_art = store_raw_artifact(
        db_session,
        source="menzili",
        job_type="INDEX_POLL",
        body=(FIXTURES_DIR / "menzili_index.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_EMBEDDED_JSON",
    )
    cards = adapter.parse_index(idx_art)
    assert len(cards) == 2
    assert cards[0].is_shop is False
    assert cards[1].is_shop is True

    det_art = store_raw_artifact(
        db_session,
        source="menzili",
        job_type="DETAIL_FETCH",
        body=(FIXTURES_DIR / "menzili_detail_owner.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_EMBEDDED_JSON",
        final_url="https://www.menzili.tn/annonces/a-vendre-maison-a-ksar-said-cmxz3ur4k000novwdklc13w16",
    )
    res = process_listing_artifact(db_session, det_art)
    assert res.canonical_property.status == "PUBLISHED"
    assert res.canonical_property.price_tnd == Decimal("120000.00")
    assert res.canonical_property.surface_m2 == Decimal("90.00")
    assert res.canonical_property.rooms_code == "S+2"
    assert res.canonical_property.contact_phone_e164 == "+21622847112"
    assert res.canonical_property.governorate == "Tunis"
    assert res.canonical_property.attributes.get("titre_bleu") is True


def test_tunisie_annonce_cp1252_and_cross_portal_dedup(db_session: Session) -> None:
    adapter = TunisieAnnonceAdapter()
    idx_art = store_raw_artifact(
        db_session,
        source="tunisie_annonce",
        job_type="INDEX_POLL",
        body=_TA_INDEX_STR.encode("cp1252"),
        content_type="text/html",
        fetch_mode="HTTP_STATIC_HTML",
    )
    cards = adapter.parse_index(idx_art)
    assert len(cards) == 1
    assert cards[0].external_id == "3485091"
    assert cards[0].detail_url == (
        "http://www.tunisie-annonce.com/Details_Annonces_Immobilier.asp?cod_ann=3485091"
    )
    assert cards[0].listed_price_tnd == Decimal("310000")

    t0 = datetime.now(UTC) - timedelta(hours=2)
    t1 = datetime.now(UTC)

    det_art = store_raw_artifact(
        db_session,
        source="tunisie_annonce",
        job_type="DETAIL_FETCH",
        body=_TA_DETAIL_STR.encode("cp1252"),
        content_type="text/html",
        fetch_mode="HTTP_STATIC_HTML",
        final_url=cards[0].detail_url,
        fetched_at=t0,
    )
    res_ta = process_listing_artifact(db_session, det_art)
    assert res_ta.canonical_property.status == "PUBLISHED"
    assert res_ta.canonical_property.transaction_type == "SALE"
    assert res_ta.canonical_property.property_type == "APARTMENT"
    assert res_ta.canonical_property.rooms_code == "S+2"
    assert res_ta.canonical_property.governorate == "Tunis"
    assert res_ta.canonical_property.delegation == "La Marsa"
    assert res_ta.canonical_property.contact_phone_e164 == "+21625682682"
    assert res_ta.canonical_property.surface_m2 == Decimal("115.00")
    assert res_ta.canonical_property.price_tnd == Decimal("310000.00")

    # Same owner reposts cheaper on Menzili -> cross-portal merge + PRICE_DROP
    menzili_repost = """<!doctype html><html><head><script type="application/ld+json">{
      "@context":"https://schema.org","@type":"Product","name":"S+2 La Marsa",
      "description":"Appartement lumineux proche mer.","sku":"cmxz99999999999999999999",
      "url":"https://www.menzili.tn/annonces/s2-marsa-cmxz99999999999999999999",
      "category":"Appartement","additionalProperty":[
        {"@type":"PropertyValue","name":"Surface","value":115},
        {"@type":"PropertyValue","name":"Chambres","value":2},
        {"@type":"PropertyValue","name":"Ville","value":"La Marsa"},
        {"@type":"PropertyValue","name":"Gouvernorat","value":"Tunis"}
      ],
      "offers":{
        "@type":"Offer","price":295000,"priceCurrency":"TND",
        "businessFunction":"http://purl.org/goodrelations/v1#Sell"
      }
    }</script></head><body><main>
      <h1>S+2 La Marsa</h1><a href="tel:25682682">Tel</a>
    </main></body></html>"""
    det_m = store_raw_artifact(
        db_session,
        source="menzili",
        job_type="DETAIL_FETCH",
        body=menzili_repost.encode("utf-8"),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_EMBEDDED_JSON",
        fetched_at=t1,
    )
    res_m = process_listing_artifact(db_session, det_m)
    assert res_m.canonical_property.id == res_ta.canonical_property.id
    assert res_m.merged_cross_portal is True
    assert "PRICE_DROP" in res_m.events_emitted
    assert res_m.canonical_property.price_tnd == Decimal("295000.00")
    assert sorted(res_m.canonical_property.sources_seen) == ["menzili", "tunisie_annonce"]


def test_afariat_robots_and_parsing(db_session: Session) -> None:
    adapter = AfariatAdapter()
    assert adapter.build_index_url(1) == "https://afariat.com/particulier/immobilier"
    assert adapter.build_index_url(2) == "https://afariat.com/particulier/immobilier/2"

    idx_art = store_raw_artifact(
        db_session,
        source="afariat",
        job_type="INDEX_POLL",
        body=(FIXTURES_DIR / "afariat_index.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_STATIC_HTML",
    )
    cards = adapter.parse_index(idx_art)
    assert len(cards) == 2
    assert cards[0].external_id == "679757ed27a02"
    assert cards[0].listed_price_tnd == Decimal("195000")
    assert cards[0].is_shop is False
    assert cards[1].is_shop is True
    assert all("advertiser-contact" not in c.detail_url for c in cards)

    det_art = store_raw_artifact(
        db_session,
        source="afariat",
        job_type="DETAIL_FETCH",
        body=(FIXTURES_DIR / "afariat_detail_owner.html").read_bytes(),
        content_type="text/html; charset=utf-8",
        fetch_mode="HTTP_STATIC_HTML",
        final_url=cards[0].detail_url,
    )
    res = process_listing_artifact(db_session, det_art)
    assert res.canonical_property.status == "PUBLISHED"
    assert res.canonical_property.price_tnd == Decimal("195000.00")
    assert res.canonical_property.surface_m2 == Decimal("80.00")
    assert res.canonical_property.governorate == "Sousse"
    assert res.canonical_property.delegation == "Sousse Jawhara"
    assert res.canonical_property.contact_mode == "SOURCE_URL_FALLBACK"


def test_multi_portal_worker_source_isolation_and_seed_api(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    # 1. Verify lease_ready_jobs(sources=...) ignores other sources
    with sqlite_session_factory() as s:
        enqueue_job(
            s,
            source="tayara",
            job_type="INDEX_POLL",
            dedup_key="iso:tayara:1",
            target_url="https://www.tayara.tn/listing/c/immobilier/?page=1",
        )
        enqueue_job(
            s,
            source="menzili",
            job_type="INDEX_POLL",
            dedup_key="iso:menzili:1",
            target_url="https://www.menzili.tn/annonces",
        )
        leased = lease_ready_jobs(s, worker_id="w_iso", limit=5, sources=["menzili"])
        assert [j.source for j in leased] == ["menzili"]
        s.rollback()

    # 2. 403 on mubawab pauses ONLY mubawab; menzili still publishes cleanly
    menzili_idx = (FIXTURES_DIR / "menzili_index.html").read_bytes()
    menzili_det = (FIXTURES_DIR / "menzili_detail_owner.html").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "mubawab.tn" in url:
            return httpx.Response(403, text="Forbidden")
        if url == "https://www.menzili.tn/annonces":
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=menzili_idx)
        if "cmxz3ur4k000novwdklc13w16" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=menzili_det)
        return httpx.Response(404, text="Not found")

    fake_now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)

    def advance_sleep(seconds: float) -> None:
        nonlocal fake_now
        fake_now += timedelta(seconds=seconds)

    fetcher = HttpFetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        resolver=lambda _h: ["93.184.216.34"],
    )
    worker = PortalPollerWorker(
        sqlite_session_factory,
        sources=["mubawab", "menzili"],
        settings=Settings(database_url="sqlite://"),
        fetcher=fetcher,
        sleep_fn=advance_sleep,
        now_fn=lambda: fake_now,
    )
    summary = worker.run_poll_cycle(
        poll_id="mp1",
        max_pages=1,
        max_detail_jobs=5,
        min_interval_ms=0,
        include_stale_checks=False,
    )
    assert summary.paused_on_gate == 1
    assert summary.published_particulier == 1
    assert summary.by_source["mubawab"]["paused_on_gate"] == 1
    assert summary.by_source["menzili"]["published_particulier"] == 1

    with sqlite_session_factory() as s:
        mub_state = s.get(SourceState, "mubawab")
        men_state = s.get(SourceState, "menzili")
        assert mub_state is not None and mub_state.enabled is False
        assert men_state is not None and men_state.enabled is True

    # 3. Generic seed-poll API endpoint across all 5 sources + 422 on invalid source
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)
    for src in ALL_PORTAL_SOURCES:
        r = client.post(
            f"/api/v1/sources/{src}/seed-poll",
            json={"poll_id": f"api_{src}", "max_pages": 1, "max_detail_jobs": 5},
        )
        assert r.status_code == 200
        assert r.json()["source"] == src
        assert r.json()["queued"] is True

    bad = client.post("/api/v1/sources/unknown_portal/seed-poll", json={})
    assert bad.status_code == 422
