from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from realescrape.db.models import RawArtifact


class ListingRemovedOnSourceError(LookupError):
    """Raised when a detail page indicates the listing was removed or 404."""


class IndexCardSummary(BaseModel):
    source: str
    external_id: str
    detail_url: str
    title: str
    listed_price_tnd: Decimal | None = None
    published_at: datetime | None = None
    is_shop: bool = False
    is_promoted: bool = False
    publisher_id: str | None = None
    publisher_name: str | None = None
    governorate: str | None = None
    delegation: str | None = None


class PortalAdapter(Protocol):
    source: str
    version: str
    fetch_mode: str
    min_interval_ms: int

    def build_index_url(self, page: int) -> str | None: ...
    def parse_index(self, artifact: RawArtifact) -> list[IndexCardSummary]: ...
    def parse_detail(self, artifact: RawArtifact) -> CandidateListing: ...


class CandidateListing(BaseModel):
    source: str
    external_id: str
    adapter_version: str
    source_url: str | None = None
    title: str
    description: str = ""
    raw_price: Decimal | None = None
    raw_surface_m2: Decimal | None = None
    raw_rooms: str | None = None
    raw_transaction_type: str | None = None
    raw_property_type: str | None = None
    governorate: str | None = None
    delegation: str | None = None
    raw_phone: str | None = None
    seller_platform_id: str | None = None
    seller_name: str | None = None
    is_shop: bool = False
    portal_ad_count: int = 0
    is_removed: bool = False
    images: list[str] = Field(default_factory=list)
    image_phashes: list[int] = Field(default_factory=list)
    image_bytes_list: list[bytes] = Field(default_factory=list, exclude=True)
    published_at: datetime | None = None
    fetched_at: datetime
    attributes: dict[str, Any] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
