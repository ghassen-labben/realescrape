from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from realescrape.adapters.base import CandidateListing
from realescrape.db.models import RawArtifact
from realescrape.extract.images import compute_dhash_int64, unsigned_to_signed_int64
from realescrape.fetch.artifacts import read_artifact_bytes
from realescrape.fetch.http_fetcher import SourceAccessGateError, detect_access_gate

FACEBOOK_ADAPTER_VERSION = "fb-compliant-intake-v1.0"


def assert_not_gated_html(html_text: str, final_url: str = "https://www.facebook.com/") -> None:
    """Enforce zero-evasion circuit breaker on Facebook login walls, checkpoints, and CAPTCHAs."""
    gate_reason = detect_access_gate(final_url, html_text)
    if gate_reason:
        raise SourceAccessGateError(gate_reason)
    low = html_text.lower()
    if "this content isn't available right now" in low or "join group" in low and "login" in low:
        raise SourceAccessGateError("Facebook private-group or login gate detected")


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _coerce_phash_list(raw_phashes: list[Any]) -> list[int]:
    result: list[int] = []
    for item in raw_phashes:
        if isinstance(item, int):
            result.append(unsigned_to_signed_int64(item))
        elif isinstance(item, str):
            val = item.strip().lower()
            if val.startswith("0x"):
                result.append(unsigned_to_signed_int64(int(val, 16)))
            else:
                try:
                    result.append(unsigned_to_signed_int64(int(val, 16)))
                except ValueError:
                    result.append(unsigned_to_signed_int64(int(val, 10)))
    return result


class FacebookAdapter:
    version = FACEBOOK_ADAPTER_VERSION

    def parse_social_clip(self, artifact: RawArtifact) -> CandidateListing:
        payload = json.loads(read_artifact_bytes(artifact).decode("utf-8"))
        source = str(payload.get("source") or artifact.source)
        raw_text = str(payload.get("raw_text") or "").strip()
        title = str(payload.get("title") or "").strip()
        if not title:
            title = (raw_text.splitlines()[0] if raw_text else "Annonce Facebook")[:160]

        post_url = payload.get("post_url") or artifact.requested_url
        ext_id = str(payload.get("external_id") or "").strip()
        if not ext_id:
            seed = (
                f"{source}|{post_url or ''}|{payload.get('seller_handle') or ''}|{raw_text[:200]}"
            )
            ext_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]

        image_bytes_list: list[bytes] = []
        image_phashes = _coerce_phash_list(payload.get("image_phashes") or [])
        for b64 in payload.get("images_base64") or []:
            if not b64:
                continue
            raw_img = base64.b64decode(b64)
            image_bytes_list.append(raw_img)
            image_phashes.append(compute_dhash_int64(raw_img))

        attrs: dict[str, Any] = dict(payload.get("attributes") or {})
        if payload.get("group_name"):
            attrs["fb_group_name"] = payload["group_name"]
        if payload.get("group_id"):
            attrs["fb_group_id"] = payload["group_id"]

        return CandidateListing(
            source=source,
            external_id=ext_id,
            adapter_version=self.version,
            source_url=post_url,
            title=title,
            description=raw_text,
            raw_phone=payload.get("phone"),
            seller_platform_id=(payload.get("seller_handle") or "").strip() or None,
            seller_name=(payload.get("seller_name") or "").strip() or None,
            is_shop=bool(payload.get("is_shop", False)),
            portal_ad_count=int(payload.get("portal_ad_count") or 0),
            images=[str(u) for u in (payload.get("image_urls") or []) if u],
            image_phashes=image_phashes,
            image_bytes_list=image_bytes_list,
            published_at=_parse_iso(payload.get("published_at")),
            fetched_at=artifact.fetched_at,
            attributes=attrs,
            raw_payload=payload,
        )

    def parse_lead_webhook(self, artifact: RawArtifact) -> CandidateListing:
        payload = json.loads(read_artifact_bytes(artifact).decode("utf-8"))
        ext_id = str(payload.get("lead_id") or payload.get("external_id") or "").strip()
        raw_text = str(payload.get("message") or payload.get("description") or "").strip()
        if not ext_id:
            ext_id = hashlib.sha256(
                f"fb_lead_webhook|{payload.get('phone') or ''}|{raw_text[:200]}".encode()
            ).hexdigest()[:24]

        title = str(payload.get("title") or "").strip() or (
            raw_text.splitlines()[0][:160] if raw_text else "Lead propriétaire Facebook"
        )
        return CandidateListing(
            source="fb_lead_webhook",
            external_id=ext_id,
            adapter_version=self.version,
            source_url=payload.get("source_url"),
            title=title,
            description=raw_text,
            raw_transaction_type=payload.get("transaction_type"),
            raw_property_type=payload.get("property_type"),
            governorate=payload.get("governorate"),
            delegation=payload.get("delegation"),
            raw_price=payload.get("price_tnd"),
            raw_surface_m2=payload.get("surface_m2"),
            raw_rooms=payload.get("rooms_code"),
            raw_phone=payload.get("phone"),
            seller_platform_id=(
                payload.get("sender_id") or payload.get("seller_handle") or ""
            ).strip()
            or None,
            seller_name=(payload.get("full_name") or payload.get("seller_name") or "").strip()
            or None,
            image_phashes=_coerce_phash_list(payload.get("image_phashes") or []),
            images=[str(u) for u in (payload.get("image_urls") or []) if u],
            published_at=_parse_iso(payload.get("created_time")),
            fetched_at=artifact.fetched_at,
            attributes={
                "intake_channel": "first_party_webhook",
                **(payload.get("attributes") or {}),
            },
            raw_payload=payload,
        )
