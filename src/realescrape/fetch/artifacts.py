from __future__ import annotations

import gzip
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import zstandard as zstd
from sqlalchemy.orm import Session

from realescrape.db.models import RawArtifact


def store_raw_artifact(
    session: Session,
    *,
    source: str,
    job_type: str,
    body: bytes,
    content_type: str,
    fetch_mode: str,
    job_id: uuid.UUID | None = None,
    requested_url: str | None = None,
    final_url: str | None = None,
    http_status: int | None = None,
    fetched_at: datetime | None = None,
    ttl_days: int = 21,
) -> RawArtifact:
    ts = fetched_at or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    compressed = zstd.ZstdCompressor(level=3).compress(body)
    artifact = RawArtifact(
        job_id=job_id,
        source=source,
        job_type=job_type,
        requested_url=requested_url,
        final_url=final_url,
        http_status=http_status,
        content_type=content_type,
        fetch_mode=fetch_mode,
        compression="zstd",
        compressed_body=compressed,
        uncompressed_bytes=len(body),
        body_sha256=hashlib.sha256(body).hexdigest(),
        fetched_at=ts,
        expires_at=ts + timedelta(days=ttl_days),
    )
    session.add(artifact)
    session.flush()
    return artifact


def read_artifact_bytes(artifact: RawArtifact) -> bytes:
    if artifact.compression == "zstd":
        return zstd.ZstdDecompressor().decompress(artifact.compressed_body)
    if artifact.compression == "gzip":
        return gzip.decompress(artifact.compressed_body)
    raise ValueError(f"Unsupported artifact compression: {artifact.compression!r}")
