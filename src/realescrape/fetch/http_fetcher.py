from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse

import httpx

from realescrape.fetch.ssrf import ResolverFn, validate_egress_url


class SourceRateLimitedError(RuntimeError):
    def __init__(self, retry_after_seconds: int, message: str = "Rate limited (HTTP 429)"):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class SourceAccessGateError(RuntimeError):
    """Raised on 401/403, login walls, checkpoints, or CAPTCHAs (never escalate to browser)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class TransientFetchError(RuntimeError):
    """Raised on transient 5xx or network failures eligible for jittered retry."""


@dataclass(frozen=True, slots=True)
class FetchResult:
    requested_url: str
    final_url: str
    http_status: int
    content_type: str
    body: bytes
    fetched_at: datetime


_GATE_PATH_RE = re.compile(r"/(login|checkpoint|recover|captcha|challenge)(/|$|\?)", re.I)
_GATE_BODY_SIGNATURES = (
    'id="login_form"',
    'name="login_form"',
    "/checkpoint/",
    "cf-challenge",
    "g-recaptcha",
    "hcaptcha",
    "you must log in to continue",
    "log in to facebook",
    "connectez-vous à facebook",
)


def parse_retry_after(header_value: str | None, default_seconds: int = 120) -> int:
    if not header_value:
        return default_seconds
    cleaned = header_value.strip()
    if cleaned.isdigit():
        return max(1, int(cleaned))
    try:
        target = parsedate_to_datetime(cleaned)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        delta = int((target - datetime.now(UTC)).total_seconds())
        return max(1, delta)
    except (TypeError, ValueError):
        return default_seconds


def detect_access_gate(final_url: str, body_text: str) -> str | None:
    parsed = urlparse(final_url)
    if _GATE_PATH_RE.search(parsed.path or ""):
        return f"Redirected to access gate URL: {final_url}"
    sample = body_text[:100_000].lower()
    for signature in _GATE_BODY_SIGNATURES:
        if signature in sample:
            return f"Access gate signature detected: {signature}"
    return None


class HttpFetcher:
    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        max_bytes: int = 5 * 1024 * 1024,
        max_redirects: int = 5,
        user_agent: str = "RealescrapeBot/0.1",
        block_private_ips: bool = True,
        resolver: ResolverFn | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.user_agent = user_agent
        self.block_private_ips = block_private_ips
        self.resolver = resolver
        self._external_client = client

    def fetch(self, url: str) -> FetchResult:
        validate_egress_url(
            url,
            block_private_ips=self.block_private_ips,
            resolver=self.resolver,
        )
        owns_client = self._external_client is None
        client = self._external_client or httpx.Client(
            timeout=self.timeout_seconds,
            follow_redirects=False,
            headers={"User-Agent": self.user_agent},
        )
        try:
            current_url = url
            for _ in range(self.max_redirects + 1):
                try:
                    with client.stream(
                        "GET",
                        current_url,
                        follow_redirects=False,
                        headers={"User-Agent": self.user_agent},
                    ) as resp:
                        if resp.status_code in {301, 302, 303, 307, 308}:
                            location = resp.headers.get("Location")
                            if not location:
                                raise TransientFetchError(
                                    f"Redirect {resp.status_code} missing Location header"
                                )
                            next_url = urljoin(current_url, location)
                            validate_egress_url(
                                next_url,
                                block_private_ips=self.block_private_ips,
                                resolver=self.resolver,
                            )
                            if _GATE_PATH_RE.search(urlparse(next_url).path or ""):
                                raise SourceAccessGateError(
                                    f"Redirected to login/checkpoint gate: {next_url}"
                                )
                            current_url = next_url
                            continue

                        if resp.status_code == 429:
                            retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                            raise SourceRateLimitedError(
                                retry_after, f"HTTP 429 from {current_url}; cooldown={retry_after}s"
                            )

                        if resp.status_code in {401, 403}:
                            raise SourceAccessGateError(
                                f"HTTP {resp.status_code} access denial from {current_url}"
                            )

                        if resp.status_code >= 500:
                            raise TransientFetchError(f"HTTP {resp.status_code} from {current_url}")

                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes():
                            total += len(chunk)
                            if total > self.max_bytes:
                                raise TransientFetchError(
                                    f"Response exceeded max_bytes={self.max_bytes}"
                                )
                            chunks.append(chunk)
                        body = b"".join(chunks)
                        content_type = resp.headers.get("Content-Type", "application/octet-stream")
                        if "html" in content_type.lower() or "facebook.com" in current_url.lower():
                            gate_reason = detect_access_gate(
                                current_url, body.decode("utf-8", errors="replace")
                            )
                            if gate_reason:
                                raise SourceAccessGateError(gate_reason)

                        return FetchResult(
                            requested_url=url,
                            final_url=str(resp.url),
                            http_status=resp.status_code,
                            content_type=content_type,
                            body=body,
                            fetched_at=datetime.now(UTC),
                        )
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    raise TransientFetchError(
                        f"Network error fetching {current_url}: {exc}"
                    ) from exc

            raise TransientFetchError(f"Exceeded max_redirects={self.max_redirects} for {url}")
        finally:
            if owns_client:
                client.close()
