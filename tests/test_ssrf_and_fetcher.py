from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import Session

from realescrape.fetch import (
    HttpFetcher,
    SourceAccessGateError,
    SourceRateLimitedError,
    SSRFBlockedError,
    validate_egress_url,
)
from realescrape.frontier import (
    enqueue_job,
    handle_access_gate,
    handle_rate_limited,
    lease_ready_jobs,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "url,ips",
    [
        ("http://127.0.0.1:8080/test", ["127.0.0.1"]),
        ("http://169.254.169.254/latest/meta-data/", ["169.254.169.254"]),
        ("http://10.0.0.5/internal", ["10.0.0.5"]),
        ("http://localhost/admin", ["127.0.0.1"]),
        ("https://evil.example/a", ["192.168.1.10"]),
        ("file:///etc/passwd", []),
    ],
)
def test_ssrf_blocks_disallowed_targets(url: str, ips: list[str]) -> None:
    with pytest.raises(SSRFBlockedError):
        validate_egress_url(url, resolver=lambda _h: ips)


def test_http_fetcher_blocks_redirect_hop_to_private_ip() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.tayara.tn":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/meta"})
        raise AssertionError("Should never follow redirect to metadata IP")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetcher = HttpFetcher(client=client, resolver=lambda _h: ["93.184.216.34"])
    with pytest.raises(SSRFBlockedError):
        fetcher.fetch("https://www.tayara.tn/listing/c/immobilier/")


def test_http_fetcher_429_retry_after_triggers_source_cooldown(db_session: Session) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "90"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetcher = HttpFetcher(client=client, resolver=lambda _h: ["93.184.216.34"])
    job = enqueue_job(
        db_session,
        source="tayara",
        job_type="INDEX_POLL",
        dedup_key="tayara:poll:1",
        target_url="https://www.tayara.tn/listing/c/immobilier/",
    )
    assert job is not None
    leased = lease_ready_jobs(db_session, worker_id="w1", limit=1)
    assert len(leased) == 1

    with pytest.raises(SourceRateLimitedError) as exc_info:
        fetcher.fetch(leased[0].target_url or "")
    assert exc_info.value.retry_after_seconds == 90

    handle_rate_limited(db_session, leased[0], exc_info.value.retry_after_seconds)
    # Source is in cooldown -> cannot lease immediately
    assert lease_ready_jobs(db_session, worker_id="w2", limit=1) == []


def test_http_fetcher_403_and_fb_login_wall_pause_source_immediately(db_session: Session) -> None:
    fb_html = (FIXTURES_DIR / "fb_login_wall.html").read_text(encoding="utf-8")

    def handler_403(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    def handler_fb(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=fb_html)

    fetcher_403 = HttpFetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler_403)),
        resolver=lambda _h: ["93.184.216.34"],
    )
    job = enqueue_job(
        db_session,
        source="tayara",
        job_type="INDEX_POLL",
        dedup_key="tayara:poll:403",
        target_url="https://www.tayara.tn/listing/c/immobilier/",
    )
    assert job is not None
    with pytest.raises(SourceAccessGateError):
        fetcher_403.fetch(job.target_url or "")

    handle_access_gate(db_session, job, "HTTP 403")
    assert job.status == "PAUSED"
    assert lease_ready_jobs(db_session, worker_id="w1", limit=1) == []

    fetcher_fb = HttpFetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler_fb)),
        resolver=lambda _h: ["157.240.1.35"],
    )
    with pytest.raises(SourceAccessGateError):
        fetcher_fb.fetch("https://www.facebook.com/groups/example/")
