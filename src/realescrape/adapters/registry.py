from __future__ import annotations

from realescrape.adapters.afariat import AfariatAdapter
from realescrape.adapters.base import PortalAdapter
from realescrape.adapters.menzili import MenziliAdapter
from realescrape.adapters.mubawab import MubawabAdapter
from realescrape.adapters.tayara import TayaraAdapter
from realescrape.adapters.tunisie_annonce import TunisieAnnonceAdapter

ALL_PORTAL_SOURCES: tuple[str, ...] = (
    "tayara",
    "mubawab",
    "menzili",
    "tunisie_annonce",
    "afariat",
)


def get_portal_adapter(source: str) -> PortalAdapter:
    if source == "tayara":
        return TayaraAdapter()
    if source == "mubawab":
        return MubawabAdapter()
    if source == "menzili":
        return MenziliAdapter()
    if source == "tunisie_annonce":
        return TunisieAnnonceAdapter()
    if source == "afariat":
        return AfariatAdapter()
    raise ValueError(f"Unsupported portal source: {source!r}")
