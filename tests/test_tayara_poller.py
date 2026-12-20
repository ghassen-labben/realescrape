from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from realescrape.api import create_app
from realescrape.config import Settings
from realescrape.db.models import (
    CanonicalProperty,
    CrawlJob,
    PropertyLifecycleEvent,
    RawArtifact,
    SourceListing,
    SourceState,
)
from realescrape.fetch import HttpFetcher
from realescrape.pipeline import emit_stale_unsold_events, process_tayara_index_artifact
from realescrape.worker import (
    TayaraPollerWorker,
    schedule_tayara_stale_checks,
    seed_tayara_index_poll,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _build_index_html(hits: list[dict], hrefs: list[tuple[str, str]]) -> bytes:
    links_html = "\n".join(f'<a href="{href}">{label}</a>' for href, label in hrefs)
    payload = {
        "props": {
            "pageProps": {
                "searchedListingsAction": {
                    "type": "SEARCH_LISTINGS",
                    "totalHitsCount": len(hits),
                    "pageNum": 1,
                    "newHits": hits,
                }
            }
        }
    }
    return (
        f"<!doctype html><html><body>{links_html}"
        f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>'
        f"</body></html>"
    ).encode()


def test_tayara_poller_end_to_end_and_watermark_rerun(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    index_html = (FIXTURES_DIR / "tayara_index.html").read_bytes()
    detail_owner = (FIXTURES_DIR / "tayara_detail_owner.html").read_bytes()
    detail_ar = (FIXTURES_DIR / "tayara_detail_dummy_ar.html").read_bytes()
    # Replace ID inside samsar fixture so it matches hit #4
    detail_samsar = (
        (FIXTURES_DIR / "tayara_detail_samsar.html")
        .read_text(encoding="utf-8")
        .replace("6b27c128d9a026896d95c099", "6b27c128d9a026896d95c004")
        .encode("utf-8")
    )

    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        if "/listing/c/immobilier/" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=index_html)
        if "6b27c128d9a026896d95c001" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=detail_owner)
        if "6b27c128d9a026896d95c003" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=detail_ar)
        if "6b27c128d9a026896d95c004" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=detail_samsar)
        return httpx.Response(404, text="Not found")

    fake_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    sleep_calls: list[float] = []

    def advance_sleep(seconds: float) -> None:
        nonlocal fake_now
        sleep_calls.append(seconds)
        fake_now += timedelta(seconds=seconds)

    fetcher = HttpFetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        resolver=lambda _h: ["93.184.216.34"],
    )
    worker = TayaraPollerWorker(
        sqlite_session_factory,
        settings=Settings(database_url="sqlite://"),
        fetcher=fetcher,
        sleep_fn=advance_sleep,
        now_fn=lambda: fake_now,
    )

    summary = worker.run_poll_cycle(
        poll_id="cycle1",
        max_pages=1,
        max_detail_jobs=10,
        max_jobs=10,
        min_interval_ms=1000,
        include_stale_checks=False,
    )
    assert summary.index_jobs_succeeded == 1
    assert summary.detail_jobs_succeeded == 3
    assert summary.shops_skipped == 1
    assert summary.published_particulier == 2
    assert summary.suppressed_pro_or_samsar == 1
    assert any(s >= 1.0 for s in sleep_calls)
    # Shop listing (#2) must never have its detail page fetched
    assert not any("6b27c128d9a026896d95c002" in u for u in requested_urls)

    # Second cycle hits watermark on card #1 -> zero detail fetches queued
    requested_urls.clear()
    summary2 = worker.run_poll_cycle(
        poll_id="cycle2",
        max_pages=1,
        max_detail_jobs=10,
        max_jobs=10,
        min_interval_ms=1000,
        include_stale_checks=False,
    )
    assert summary2.index_jobs_succeeded == 1
    assert summary2.watermark_hits == 1
    assert summary2.detail_jobs_succeeded == 0
    assert len(requested_urls) == 1


def test_multipage_index_poll_preserves_page1_watermark(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    p1_html = _build_index_html(
        hits=[
            {
                "id": "aaaaaaaaaaaaaaaaaaaaaaaa",
                "title": "Newest on P1",
                "price": 200000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T12:00:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
            {
                "id": "bbbbbbbbbbbbbbbbbbbbbbbb",
                "title": "Second on P1",
                "price": 220000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T11:50:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
        ],
        hrefs=[
            ("/item/appartements/tunis/la-marsa/a/aaaaaaaaaaaaaaaaaaaaaaaa/", "A"),
            ("/item/appartements/tunis/la-marsa/b/bbbbbbbbbbbbbbbbbbbbbbbb/", "B"),
        ],
    )
    p2_html = _build_index_html(
        hits=[
            {
                "id": "cccccccccccccccccccccccc",
                "title": "New on P2",
                "price": 240000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T11:40:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
            {
                "id": "dddddddddddddddddddddddd",
                "title": "Previous Watermark",
                "price": 260000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T11:30:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
        ],
        hrefs=[
            ("/item/appartements/tunis/la-marsa/c/cccccccccccccccccccccccc/", "C"),
            ("/item/appartements/tunis/la-marsa/d/dddddddddddddddddddddddd/", "D"),
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "page=1" in str(request.url):
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=p1_html)
        if "page=2" in str(request.url):
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=p2_html)
        return httpx.Response(404)

    with sqlite_session_factory() as s:
        st = SourceState(
            source="tayara",
            enabled=True,
            min_interval_ms=0,
            latest_watermark_external_id="dddddddddddddddddddddddd",
        )
        s.add(st)
        s.flush()
        seed_tayara_index_poll(
            s,
            poll_id="mp1",
            max_pages=3,
            max_detail_jobs=10,
            min_interval_ms=0,
        )
        s.commit()

    worker = TayaraPollerWorker(
        sqlite_session_factory,
        settings=Settings(database_url="sqlite://"),
        fetcher=HttpFetcher(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            resolver=lambda _h: ["93.184.216.34"],
        ),
        sleep_fn=lambda _s: None,
    )
    # Only run the INDEX_POLL jobs (limit=2 since P1 queues P2 at priority 15 vs details at 20)
    summary = worker.drain_frontier(max_jobs=2)
    assert summary.index_jobs_succeeded == 2
    assert summary.watermark_hits == 1

    with sqlite_session_factory() as s:
        st = s.get(SourceState, "tayara")
        assert st is not None
        assert st.latest_watermark_external_id == "aaaaaaaaaaaaaaaaaaaaaaaa"
        detail_ids = sorted(
            j.external_id
            for j in s.scalars(select(CrawlJob).where(CrawlJob.job_type == "DETAIL_FETCH")).all()
        )
        assert detail_ids == [
            "aaaaaaaaaaaaaaaaaaaaaaaa",
            "bbbbbbbbbbbbbbbbbbbbbbbb",
            "cccccccccccccccccccccccc",
        ]


def test_stale_check_404_archives_property_and_emits_removed(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    detail_owner = (FIXTURES_DIR / "tayara_detail_owner.html").read_bytes()
    served_404 = False

    def handler(request: httpx.Request) -> httpx.Response:
        if "/listing/c/immobilier/" in str(request.url):
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=(FIXTURES_DIR / "tayara_index.html").read_bytes(),
            )
        if served_404:
            return httpx.Response(404, headers={"Content-Type": "text/html"}, text="Gone")
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=detail_owner)

    fake_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    worker = TayaraPollerWorker(
        sqlite_session_factory,
        settings=Settings(database_url="sqlite://"),
        fetcher=HttpFetcher(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            resolver=lambda _h: ["93.184.216.34"],
        ),
        sleep_fn=lambda _s: None,
        now_fn=lambda: fake_now,
    )
    worker.run_poll_cycle(
        poll_id="sc1",
        max_pages=1,
        max_detail_jobs=1,
        max_jobs=2,
        min_interval_ms=0,
        include_stale_checks=False,
    )

    # Check STALE_UNSOLD emitted at +25 days
    with sqlite_session_factory() as s:
        sl = s.scalar(
            select(SourceListing).where(SourceListing.external_id == "6b27c128d9a026896d95c001")
        )
        assert sl is not None
        assert sl.is_active is True
        emitted = emit_stale_unsold_events(s, older_than_days=21, now=fake_now + timedelta(days=25))
        assert emitted == 1
        # Schedule stale check now that listing is >24h old
        queued = schedule_tayara_stale_checks(
            s, recheck_after_hours=24, now=fake_now + timedelta(hours=30)
        )
        assert queued == 1
        s.commit()

    served_404 = True
    fake_now = fake_now + timedelta(hours=30)
    summary = worker.drain_frontier(max_jobs=5)
    assert summary.stale_checks_succeeded == 1
    assert summary.removed_listings == 1

    with sqlite_session_factory() as s:
        sl = s.scalar(
            select(SourceListing).where(SourceListing.external_id == "6b27c128d9a026896d95c001")
        )
        assert sl is not None and sl.is_active is False
        prop = s.get(CanonicalProperty, sl.canonical_property_id)
        assert prop is not None and prop.status == "ARCHIVED_REMOVED"
        events = list(
            s.scalars(
                select(PropertyLifecycleEvent.event_type).where(
                    PropertyLifecycleEvent.canonical_property_id == prop.id
                )
            ).all()
        )
        assert "STALE_UNSOLD" in events
        assert "REMOVED" in events


def test_parser_failure_keeps_raw_artifact_and_does_not_retry_http(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body>Broken markup without Next data</body></html>",
        )

    worker = TayaraPollerWorker(
        sqlite_session_factory,
        settings=Settings(database_url="sqlite://"),
        fetcher=HttpFetcher(
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            resolver=lambda _h: ["93.184.216.34"],
        ),
        sleep_fn=lambda _s: None,
    )
    summary = worker.run_poll_cycle(
        poll_id="broken1",
        max_pages=1,
        max_detail_jobs=5,
        max_jobs=5,
        min_interval_ms=0,
        include_stale_checks=False,
    )
    assert summary.parser_failures == 1
    assert calls == 1

    with sqlite_session_factory() as s:
        job = s.scalar(select(CrawlJob).where(CrawlJob.job_type == "INDEX_POLL"))
        assert job is not None
        assert job.status == "FAILED"
        assert "ParserError" in (job.last_error or "")
        artifacts = s.scalars(select(RawArtifact)).all()
        assert len(artifacts) == 1

        # Confirm zero retry on subsequent drain
        assert worker.drain_frontier(max_jobs=5).jobs_executed == 0
        assert calls == 1

        # Confirm deterministic replay helper works on valid retained artifact
        valid_art = RawArtifact(
            source="tayara",
            job_type="INDEX_POLL",
            content_type="text/html",
            fetch_mode="HTTP_EMBEDDED_JSON",
            compression="zstd",
            compressed_body=__import__("zstandard")
            .ZstdCompressor()
            .compress((FIXTURES_DIR / "tayara_index.html").read_bytes()),
            uncompressed_bytes=len((FIXTURES_DIR / "tayara_index.html").read_bytes()),
            body_sha256="0" * 64,
            fetched_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(days=21),
        )
        s.add(valid_art)
        s.flush()
        idx_res = process_tayara_index_artifact(s, valid_art)
        assert idx_res.cards_seen == 4


def test_seed_poll_api_endpoint(sqlite_session_factory: sessionmaker[Session]) -> None:
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)
    r1 = client.post(
        "/api/v1/sources/tayara/seed-poll",
        json={"poll_id": "api_p1", "max_pages": 2, "max_detail_jobs": 5},
    )
    assert r1.status_code == 200
    assert r1.json()["queued"] is True

    # Idempotent dedup on same poll_id
    r2 = client.post(
        "/api/v1/sources/tayara/seed-poll",
        json={"poll_id": "api_p1", "max_pages": 2, "max_detail_jobs": 5},
    )
    assert r2.status_code == 200
    assert r2.json()["queued"] is False


def test_tayara_backfill_ignores_watermark_and_skips_unchanged(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    def _detail_html(ext_id: str, title: str, price: int, phone: str) -> bytes:
        payload = {
            "props": {
                "pageProps": {
                    "adDetails": {
                        "id": ext_id,
                        "title": title,
                        "description": f"{title} - {phone}",
                        "price": price,
                        "phone": phone,
                        "publishedOn": "2026-12-20T12:00:00Z",
                        "location": {"governorate": "Tunis", "delegation": "La Marsa"},
                        "adParams": [
                            {"label": "Type de transaction", "value": "À Vendre"},
                            {"label": "Surface", "value": "110"},
                            {"label": "Salles de bains", "value": "1"},
                            {"label": "Chambres", "value": "2"},
                        ],
                        "images": [],
                    },
                    "adUserData": {"name": f"Owner {ext_id[-2:]}", "isShop": False},
                    "countAdByUser": 1,
                }
            }
        }
        return (
            "<!doctype html><html><body>"
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>'
            "</body></html>"
        ).encode()

    p1_html = _build_index_html(
        hits=[
            {
                "id": "111111111111111111111111",
                "title": "Ad 1",
                "price": 250000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T12:00:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
            {
                "id": "222222222222222222222222",
                "title": "Ad 2",
                "price": 260000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T11:50:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
        ],
        hrefs=[
            ("/item/appartements/tunis/la-marsa/ad1/111111111111111111111111/", "Ad 1"),
            ("/item/appartements/tunis/la-marsa/ad2/222222222222222222222222/", "Ad 2"),
        ],
    )
    p2_html = _build_index_html(
        hits=[
            {
                "id": "333333333333333333333333",
                "title": "Ad 3",
                "price": 270000,
                "metadata": {
                    "publisher": {"isShop": False},
                    "publishedOn": "2026-12-20T11:40:00Z",
                },
                "location": {"governorate": "Tunis", "delegation": "La Marsa"},
            },
        ],
        hrefs=[
            ("/item/appartements/tunis/la-marsa/ad3/333333333333333333333333/", "Ad 3"),
        ],
    )

    detail_fetches: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "page=2" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=p2_html)
        if "/listing/c/immobilier/" in url:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=p1_html)
        if "111111111111111111111111" in url:
            detail_fetches.append("ad1")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=_detail_html("111111111111111111111111", "S+2 Ad 1", 250000, "20111001"),
            )
        if "222222222222222222222222" in url:
            detail_fetches.append("ad2")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=_detail_html("222222222222222222222222", "S+2 Ad 2", 260000, "20111002"),
            )
        if "333333333333333333333333" in url:
            detail_fetches.append("ad3")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=_detail_html("333333333333333333333333", "S+2 Ad 3", 270000, "20111003"),
            )
        return httpx.Response(404, text="Not found")

    fake_now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)

    def advance_sleep(seconds: float) -> None:
        nonlocal fake_now
        fake_now += timedelta(seconds=seconds)

    fetcher = HttpFetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        resolver=lambda _h: ["93.184.216.34"],
    )
    worker = TayaraPollerWorker(
        sqlite_session_factory,
        settings=Settings(database_url="sqlite://"),
        fetcher=fetcher,
        sleep_fn=advance_sleep,
        now_fn=lambda: fake_now,
    )

    # First small poll fetches only Ad 1 and sets page-1 watermark to Ad 1
    s1 = worker.run_poll_cycle(
        poll_id="cap1",
        max_pages=1,
        max_detail_jobs=1,
        max_jobs=10,
        min_interval_ms=0,
        include_stale_checks=False,
    )
    assert s1.detail_jobs_succeeded == 1
    assert detail_fetches == ["ad1"]

    # Normal incremental rerun stops immediately at watermark Ad 1
    detail_fetches.clear()
    s2 = worker.run_poll_cycle(
        poll_id="inc2",
        max_pages=2,
        max_detail_jobs=10,
        max_jobs=15,
        min_interval_ms=0,
        include_stale_checks=False,
    )
    assert s2.watermark_hits == 1
    assert detail_fetches == []

    # Backfill ignores watermark, skips unchanged Ad 1, fetches Ad 2 (p1) and Ad 3 (p2)
    detail_fetches.clear()
    s3 = worker.run_poll_cycle(
        poll_id="bf3",
        max_pages=2,
        max_detail_jobs=10,
        max_jobs=15,
        min_interval_ms=0,
        include_stale_checks=False,
        ignore_watermark=True,
    )
    assert s3.index_jobs_succeeded == 2
    assert s3.watermark_hits == 0
    assert detail_fetches == ["ad2", "ad3"]
