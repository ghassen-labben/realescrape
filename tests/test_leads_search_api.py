from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from realescrape.api import create_app
from realescrape.config import Settings
from realescrape.db.models import (
    Advertiser,
    CanonicalProperty,
    PropertyLifecycleEvent,
    PropertyPhoto,
    SourceListing,
)


def _seed_leads(factory: sessionmaker[Session]) -> dict[str, str]:
    now = datetime.now(UTC)
    ids: dict[str, str] = {}
    with factory() as s:
        adv_low = Advertiser(
            classification="PARTICULIER",
            samsar_score=0.08,
            display_name="Amine",
            distinct_properties_count=1,
            distinct_delegations_count=1,
            first_seen_at=now - timedelta(days=5),
            last_seen_at=now - timedelta(hours=1),
        )
        adv_mid = Advertiser(
            classification="PARTICULIER",
            samsar_score=0.35,
            display_name="Sonia",
            distinct_properties_count=2,
            distinct_delegations_count=2,
            first_seen_at=now - timedelta(days=20),
            last_seen_at=now - timedelta(days=1),
        )
        adv_pro = Advertiser(
            classification="PRO_OR_SAMSAR",
            samsar_score=0.9,
            display_name="Agence Exemple",
            distinct_properties_count=8,
            distinct_delegations_count=5,
            first_seen_at=now - timedelta(days=10),
            last_seen_at=now - timedelta(hours=2),
        )
        s.add_all([adv_low, adv_mid, adv_pro])
        s.flush()

        p_marsa = CanonicalProperty(
            advertiser_id=adv_low.id,
            transaction_type="SALE",
            property_type="APARTMENT",
            governorate="Tunis",
            delegation="La Marsa",
            price_tnd=Decimal("320000.00"),
            initial_price_tnd=Decimal("350000.00"),
            last_price_drop_tnd=Decimal("30000.00"),
            surface_m2=Decimal("120.00"),
            rooms_code="S+2",
            contact_phone_e164="+21620111222",
            contact_mode="PHONE",
            no_agencies_declared=True,
            primary_title="Appartement lumineux S+2 vue dégagée",
            primary_description="Titre bleu, ascenseur, chauffage central, proche plage",
            primary_source_url="https://www.tayara.tn/item/marsa-1/",
            sources_seen=["tayara", "fb_marketplace"],
            source_listings_count=2,
            status="PUBLISHED",
            attributes={"titre_bleu": True, "elevator": True, "central_heating": True},
            first_seen_at=now - timedelta(days=10),
            last_seen_at=now - timedelta(hours=1),
        )
        p_sousse = CanonicalProperty(
            advertiser_id=adv_mid.id,
            transaction_type="RENT",
            property_type="VILLA_HOUSE",
            governorate="Sousse",
            delegation="Sousse",
            price_tnd=Decimal("1800.00"),
            surface_m2=Decimal("180.00"),
            rooms_code="S+3",
            contact_handle="fb_group:seller_sousse",
            contact_mode="INBOX_ONLY",
            no_agencies_declared=False,
            primary_title="Villa moderne avec piscine",
            primary_description="Climatisation et jardin, contact en inbox SVP",
            primary_source_url="https://www.facebook.com/groups/sousse/1",
            sources_seen=["fb_group"],
            source_listings_count=1,
            status="PUBLISHED",
            attributes={"pool": True, "air_conditioning": True},
            first_seen_at=now - timedelta(days=3),
            last_seen_at=now - timedelta(hours=4),
        )
        p_hammam_sousse = CanonicalProperty(
            advertiser_id=adv_low.id,
            transaction_type="SHORT_RENT",
            property_type="APARTMENT",
            governorate="Sousse",
            delegation="Hammam Sousse",
            price_tnd=Decimal("120.00"),
            surface_m2=Decimal("75.00"),
            rooms_code="S+1",
            contact_phone_e164="+21650333444",
            contact_mode="PHONE",
            no_agencies_declared=False,
            primary_title="Studio vacances Kantaoui",
            primary_description="Location estivale proche mer",
            primary_source_url="https://www.tayara.tn/item/hs-1/",
            sources_seen=["tayara"],
            source_listings_count=1,
            status="PUBLISHED",
            attributes={"air_conditioning": True},
            first_seen_at=now - timedelta(hours=12),
            last_seen_at=now - timedelta(hours=2),
        )
        p_land_no_price = CanonicalProperty(
            advertiser_id=adv_mid.id,
            transaction_type="SALE",
            property_type="LAND_FARM",
            governorate="Ben Arous",
            delegation="Hammam Chott",
            price_tnd=None,
            surface_m2=None,
            rooms_code=None,
            contact_mode="SOURCE_URL_FALLBACK",
            no_agencies_declared=False,
            primary_title="Terrain constructible angle",
            primary_description="Terrain résidentiel avec titre bleu individuel",
            primary_source_url="https://www.tayara.tn/item/land-1/",
            sources_seen=["tayara"],
            source_listings_count=1,
            status="PUBLISHED",
            attributes={"titre_bleu": True},
            first_seen_at=now - timedelta(days=25),
            last_seen_at=now - timedelta(days=2),
        )
        p_dnc = CanonicalProperty(
            advertiser_id=adv_low.id,
            transaction_type="SALE",
            property_type="APARTMENT",
            governorate="Tunis",
            delegation="El Menzah",
            price_tnd=Decimal("250000.00"),
            surface_m2=Decimal("100.00"),
            rooms_code="S+2",
            contact_phone_e164="+21622999888",
            contact_mode="PHONE",
            primary_title="Opt-out apartment",
            status="SUPPRESSED_DNC",
            first_seen_at=now - timedelta(days=1),
            last_seen_at=now - timedelta(hours=3),
        )
        p_pro = CanonicalProperty(
            advertiser_id=adv_pro.id,
            transaction_type="SALE",
            property_type="OFFICE",
            governorate="Tunis",
            delegation="Lac 2",
            price_tnd=Decimal("450000.00"),
            surface_m2=Decimal("140.00"),
            contact_mode="PHONE",
            primary_title="Bureau pro agence",
            status="PUBLISHED",
            first_seen_at=now - timedelta(days=1),
            last_seen_at=now - timedelta(hours=3),
        )
        s.add_all([p_marsa, p_sousse, p_hammam_sousse, p_land_no_price, p_dnc, p_pro])
        s.flush()

        sl_tayara_marsa = SourceListing(
            source="tayara",
            external_id="tayara_marsa",
            canonical_property_id=p_marsa.id,
            advertiser_id=adv_low.id,
            source_url="https://www.tayara.tn/item/marsa-1/",
            adapter_version="v1",
            canonical_field_hash="h1",
            listed_price_tnd=Decimal("320000.00"),
            last_fetched_at=now - timedelta(hours=1),
        )
        s.add_all(
            [
                sl_tayara_marsa,
                SourceListing(
                    source="fb_marketplace",
                    external_id="fb_marsa",
                    canonical_property_id=p_marsa.id,
                    advertiser_id=adv_low.id,
                    source_url="https://www.facebook.com/marketplace/item/1",
                    adapter_version="v1",
                    canonical_field_hash="h2",
                    listed_price_tnd=Decimal("350000.00"),
                    last_fetched_at=now - timedelta(hours=6),
                ),
                SourceListing(
                    source="fb_group",
                    external_id="fbg_sousse",
                    canonical_property_id=p_sousse.id,
                    advertiser_id=adv_mid.id,
                    source_url="https://www.facebook.com/groups/sousse/1",
                    adapter_version="v1",
                    canonical_field_hash="h3",
                    listed_price_tnd=Decimal("1800.00"),
                    last_fetched_at=now - timedelta(hours=4),
                ),
                SourceListing(
                    source="tayara",
                    external_id="tayara_hs",
                    canonical_property_id=p_hammam_sousse.id,
                    advertiser_id=adv_low.id,
                    source_url="https://www.tayara.tn/item/hs-1/",
                    adapter_version="v1",
                    canonical_field_hash="h4",
                    listed_price_tnd=Decimal("120.00"),
                    last_fetched_at=now - timedelta(hours=2),
                ),
                SourceListing(
                    source="tayara",
                    external_id="tayara_land",
                    canonical_property_id=p_land_no_price.id,
                    advertiser_id=adv_mid.id,
                    source_url="https://www.tayara.tn/item/land-1/",
                    adapter_version="v1",
                    canonical_field_hash="h5",
                    last_fetched_at=now - timedelta(days=2),
                ),
            ]
        )
        s.flush()
        s.add_all(
            [
                PropertyPhoto(
                    canonical_property_id=p_marsa.id,
                    source_listing_id=sl_tayara_marsa.id,
                    image_url="https://img.example.com/marsa-1.jpg",
                    phash_int=12345,
                ),
                PropertyLifecycleEvent(
                    canonical_property_id=p_marsa.id,
                    event_type="NEW_OWNER_LEAD",
                    new_price_tnd=Decimal("350000.00"),
                    occurred_at=now - timedelta(days=10),
                ),
                PropertyLifecycleEvent(
                    canonical_property_id=p_marsa.id,
                    event_type="PRICE_DROP",
                    old_price_tnd=Decimal("350000.00"),
                    new_price_tnd=Decimal("320000.00"),
                    occurred_at=now - timedelta(hours=1),
                ),
                PropertyLifecycleEvent(
                    canonical_property_id=p_land_no_price.id,
                    event_type="STALE_UNSOLD",
                    occurred_at=now - timedelta(days=2),
                ),
                PropertyLifecycleEvent(
                    canonical_property_id=p_sousse.id,
                    event_type="RELISTED",
                    new_price_tnd=Decimal("1800.00"),
                    occurred_at=now - timedelta(hours=4),
                ),
            ]
        )
        s.commit()

        ids = {
            "marsa": str(p_marsa.id),
            "sousse": str(p_sousse.id),
            "hammam_sousse": str(p_hammam_sousse.id),
            "land": str(p_land_no_price.id),
            "dnc": str(p_dnc.id),
            "pro": str(p_pro.id),
        }
    return ids


def test_leads_filters_sorting_pagination_and_cors(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    ids = _seed_leads(sqlite_session_factory)
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    # CORS preflight
    preflight = client.options(
        "/api/v1/leads",
        headers={
            "Origin": "http://localhost:4200",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:4200"

    # Full count excludes DNC and PRO_OR_SAMSAR
    base = client.get("/api/v1/leads")
    assert base.status_code == 200
    data = base.json()
    assert data["total"] == 4
    assert data["count"] == 4
    assert data["offset"] == 0
    assert data["limit"] == 50

    # Text search across description & title
    assert [i["id"] for i in client.get("/api/v1/leads?q=estivale").json()["items"]] == [
        ids["hammam_sousse"]
    ]
    assert {i["id"] for i in client.get("/api/v1/leads?q=titre bleu").json()["items"]} == {
        ids["marsa"],
        ids["land"],
    }

    # Exact delegation match (Sousse must NOT match Hammam Sousse)
    res_deleg = client.get("/api/v1/leads?governorate=sousse&delegation=sousse").json()
    assert [i["id"] for i in res_deleg["items"]] == [ids["sousse"]]

    # Multi-select transaction_type + property_type (repeated & CSV)
    res_tx = client.get("/api/v1/leads?transaction_type=RENT&transaction_type=SHORT_RENT").json()
    assert {i["id"] for i in res_tx["items"]} == {ids["sousse"], ids["hammam_sousse"]}
    res_pt = client.get("/api/v1/leads?property_type=APARTMENT,LAND_FARM").json()
    assert {i["id"] for i in res_pt["items"]} == {ids["marsa"], ids["hammam_sousse"], ids["land"]}

    # Rooms code normalization (URL "+" decoded as space "S 2")
    res_rooms = client.get("/api/v1/leads?rooms_code=S%202").json()
    assert [i["id"] for i in res_rooms["items"]] == [ids["marsa"]]
    res_rooms_plus = client.get("/api/v1/leads?rooms_code=S%2B2,S%2B3").json()
    assert {i["id"] for i in res_rooms_plus["items"]} == {ids["marsa"], ids["sousse"]}

    # Price & surface range
    res_price = client.get("/api/v1/leads?min_price=1000&max_price=350000").json()
    assert {i["id"] for i in res_price["items"]} == {ids["marsa"], ids["sousse"]}
    res_surf = client.get("/api/v1/leads?min_surface=100&max_surface=150").json()
    assert [i["id"] for i in res_surf["items"]] == [ids["marsa"]]

    # Source filter via SourceListing subquery
    res_src = client.get("/api/v1/leads?source=fb_marketplace").json()
    assert [i["id"] for i in res_src["items"]] == [ids["marsa"]]
    res_src_multi = client.get("/api/v1/leads?source=fb_group,fb_marketplace").json()
    assert {i["id"] for i in res_src_multi["items"]} == {ids["marsa"], ids["sousse"]}

    # Contact mode & event_type
    assert [
        i["id"] for i in client.get("/api/v1/leads?contact_mode=INBOX_ONLY").json()["items"]
    ] == [ids["sousse"]]
    assert [
        i["id"] for i in client.get("/api/v1/leads?event_type=STALE_UNSOLD").json()["items"]
    ] == [ids["land"]]
    assert {
        i["id"] for i in client.get("/api/v1/leads?event_type=PRICE_DROP,RELISTED").json()["items"]
    } == {ids["marsa"], ids["sousse"]}

    # Boolean JSON feature filters + 422 on invalid feature
    assert {i["id"] for i in client.get("/api/v1/leads?feature=titre_bleu").json()["items"]} == {
        ids["marsa"],
        ids["land"],
    }
    assert [
        i["id"]
        for i in client.get("/api/v1/leads?feature=pool&feature=air_conditioning").json()["items"]
    ] == [ids["sousse"]]
    assert client.get("/api/v1/leads?feature=unknown_flag").status_code == 422

    # Flags: has_price_drop, multi_portal_only, exclude_no_agencies_declared, max_samsar_score
    assert [i["id"] for i in client.get("/api/v1/leads?has_price_drop=true").json()["items"]] == [
        ids["marsa"]
    ]
    assert [
        i["id"] for i in client.get("/api/v1/leads?multi_portal_only=true").json()["items"]
    ] == [ids["marsa"]]
    res_excl = client.get("/api/v1/leads?exclude_no_agencies_declared=true").json()
    assert ids["marsa"] not in {i["id"] for i in res_excl["items"]}
    assert res_excl["total"] == 3
    res_score = client.get("/api/v1/leads?max_samsar_score=0.2").json()
    assert {i["id"] for i in res_score["items"]} == {ids["marsa"], ids["hammam_sousse"]}

    # Date window filter
    cutoff = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    recent = client.get("/api/v1/leads", params={"first_seen_after": cutoff}).json()
    assert {i["id"] for i in recent["items"]} == {ids["sousse"], ids["hammam_sousse"]}
    older = client.get("/api/v1/leads", params={"first_seen_before": cutoff}).json()
    assert {i["id"] for i in older["items"]} == {ids["marsa"], ids["land"]}

    # Sorting modes (including NULLS LAST)
    assert [i["id"] for i in client.get("/api/v1/leads?sort=newest").json()["items"]] == [
        ids["marsa"],
        ids["hammam_sousse"],
        ids["sousse"],
        ids["land"],
    ]
    assert [i["id"] for i in client.get("/api/v1/leads?sort=oldest").json()["items"]] == [
        ids["land"],
        ids["marsa"],
        ids["sousse"],
        ids["hammam_sousse"],
    ]
    assert [i["id"] for i in client.get("/api/v1/leads?sort=price_asc").json()["items"]] == [
        ids["hammam_sousse"],
        ids["sousse"],
        ids["marsa"],
        ids["land"],
    ]
    assert [i["id"] for i in client.get("/api/v1/leads?sort=price_desc").json()["items"]] == [
        ids["marsa"],
        ids["sousse"],
        ids["hammam_sousse"],
        ids["land"],
    ]
    assert [i["id"] for i in client.get("/api/v1/leads?sort=surface_desc").json()["items"]] == [
        ids["sousse"],
        ids["marsa"],
        ids["hammam_sousse"],
        ids["land"],
    ]
    assert [i["id"] for i in client.get("/api/v1/leads?sort=surface_asc").json()["items"]] == [
        ids["hammam_sousse"],
        ids["marsa"],
        ids["sousse"],
        ids["land"],
    ]
    assert client.get("/api/v1/leads?sort=price_drop_desc").json()["items"][0]["id"] == ids["marsa"]
    score_ids = [i["id"] for i in client.get("/api/v1/leads?sort=samsar_score_asc").json()["items"]]
    assert score_ids[:2] == [ids["marsa"], ids["hammam_sousse"]]

    # Enriched fields: price_per_m2, lifecycle_events, thumbnail_url
    marsa_item = client.get("/api/v1/leads?rooms_code=S%2B2").json()["items"][0]
    assert marsa_item["price_per_m2"] == "2666.67"
    assert marsa_item["lifecycle_events"] == ["NEW_OWNER_LEAD", "PRICE_DROP"]
    assert marsa_item["thumbnail_url"] == "https://img.example.com/marsa-1.jpg"
    assert marsa_item["source_listings_count"] == 2

    # Pagination
    p1 = client.get("/api/v1/leads?sort=newest&limit=2&offset=0").json()
    p2 = client.get("/api/v1/leads?sort=newest&limit=2&offset=2").json()
    assert p1["total"] == 4
    assert p1["count"] == 2
    assert p2["total"] == 4
    assert p2["count"] == 2
    assert {i["id"] for i in p1["items"]}.isdisjoint({i["id"] for i in p2["items"]})


def test_leads_facets_and_detail_endpoints(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    ids = _seed_leads(sqlite_session_factory)
    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    facets = client.get("/api/v1/leads/facets")
    assert facets.status_code == 200
    f = facets.json()
    assert f["total_published"] == 4
    sousse_gov = next(g for g in f["governorates"] if g["value"] == "Sousse")
    assert sousse_gov["count"] == 2
    assert {d["value"] for d in sousse_gov["delegations"]} == {"Sousse", "Hammam Sousse"}
    assert f["price_range"] == {"min": "120.00", "max": "320000.00"}
    assert f["surface_range"] == {"min": "75.00", "max": "180.00"}
    sources_map = {x["value"]: x["count"] for x in f["sources"]}
    assert sources_map == {"tayara": 3, "fb_marketplace": 1, "fb_group": 1}
    feat_map = {x["value"]: x["count"] for x in f["features"]}
    assert feat_map["titre_bleu"] == 2
    assert feat_map["pool"] == 1
    assert feat_map["air_conditioning"] == 2

    # Full detail endpoint
    detail = client.get(f"/api/v1/leads/{ids['marsa']}")
    assert detail.status_code == 200
    d = detail.json()
    assert d["id"] == ids["marsa"]
    assert d["advertiser"]["display_name"] == "Amine"
    assert len(d["source_listings"]) == 2
    assert len(d["photos"]) == 1
    assert [e["event_type"] for e in d["events"]] == ["PRICE_DROP", "NEW_OWNER_LEAD"]

    # Suppressed DNC, PRO_OR_SAMSAR, and unknown ID return 404
    assert client.get(f"/api/v1/leads/{ids['dnc']}").status_code == 404
    assert client.get(f"/api/v1/leads/{ids['pro']}").status_code == 404
    assert client.get(f"/api/v1/leads/{uuid.uuid4()}").status_code == 404


def test_leads_governorate_alias_query_normalization(
    sqlite_session_factory: sessionmaker[Session],
) -> None:
    now = datetime.now(UTC)
    with sqlite_session_factory() as s:
        adv = Advertiser(
            classification="PARTICULIER",
            samsar_score=0.05,
            display_name="Owner Gov",
            distinct_properties_count=2,
            distinct_delegations_count=2,
            first_seen_at=now,
            last_seen_at=now,
        )
        s.add(adv)
        s.flush()
        p_manouba = CanonicalProperty(
            advertiser_id=adv.id,
            transaction_type="SALE",
            property_type="APARTMENT",
            governorate="Manouba",
            delegation="Denden",
            price_tnd=Decimal("180000.00"),
            contact_mode="PHONE",
            primary_title="Appartement Denden",
            status="PUBLISHED",
            first_seen_at=now,
            last_seen_at=now,
        )
        p_beja = CanonicalProperty(
            advertiser_id=adv.id,
            transaction_type="SALE",
            property_type="LAND_FARM",
            governorate="Béja",
            delegation="Béja Nord",
            price_tnd=Decimal("120000.00"),
            contact_mode="PHONE",
            primary_title="Terrain Béja",
            status="PUBLISHED",
            first_seen_at=now,
            last_seen_at=now,
        )
        s.add_all([p_manouba, p_beja])
        s.commit()
        manouba_id = str(p_manouba.id)
        beja_id = str(p_beja.id)

    app = create_app(
        settings=Settings(database_url="sqlite://"),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(app)

    res_manouba = client.get("/api/v1/leads", params={"governorate": "La Manouba"})
    assert res_manouba.status_code == 200
    assert [i["id"] for i in res_manouba.json()["items"]] == [manouba_id]

    res_beja = client.get("/api/v1/leads", params={"governorate": "beja"})
    assert res_beja.status_code == 200
    assert [i["id"] for i in res_beja.json()["items"]] == [beja_id]
