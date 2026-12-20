# Architecture Challenges & Decision Record

This document records the 8 challenges raised against the original generic scraping reference `AGENTS.md` (tailored for a Tunisian real-estate FSBO/FRBO / *pige immobilière* B2B platform), the compliance and pipeline design for Facebook Marketplace & Groups, **ADR-001** (Accepted/Locked: Python 3.12 vs. Java 21 / Spring Boot), and **ADR-002** (Accepted/Locked: `PostgreSQL 16+` with `JSONB` vs. pure NoSQL).

---

## Challenges 1–7 (vs. Original Generic Scraping Reference)

### Challenge 1 — Generic Open-Web BFS Frontier vs. Two-Stage Classifieds Monitor

- **Original rule:** Generic link-graph crawler (`Discovered links -> Frontier`, bounded depth, relative link resolution).
- **Why it was off:** Monitoring ~5–8 known Tunisian portals (Tayara, Mubawab, Menzili, Afariat, Affare, Tunisie-Annonce) is **not** open-web discovery. A generic BFS frontier wastes request budgets re-crawling pagination trees, search facets, and already-seen ads while hurting lead freshness.
- **Adopted architecture:** Replace generic link discovery with three explicit job types:
  1. **`INDEX_POLL`** (high frequency): fetch listing search pages sorted by *"newest"* with a **`stop-on-known-watermark` early pagination exit** (cuts >90% of requests and yields <5 min lead freshness).
  2. **`DETAIL_FETCH`** (event-driven): queued only when `(source, external_id, listed_price, updated_at)` is unseen or changed on the index card.
  3. **`STALE_CHECK`** (low frequency): periodic revisits of active published listings to confirm whether they are still live or removed.

### Challenge 2 — Missing Embedded/Hydration JSON Tier & Unnecessary Selenium Support

- **Original rule:** Jumped straight from `HTTP + jsoup` to `Playwright or Selenium`, giving Selenium/Grid equal footing.
- **Why it was off:** Modern portals (e.g., Next.js/React portals like Tayara, or sites embedding `__NEXT_DATA__`, RSC payloads, or `application/ld+json`) often deliver clean structured JSON inside the initial HTTP response. Extracting embedded JSON over plain HTTP is far more resilient to CSS redesigns than HTML selectors and avoids browser RAM overhead. Additionally, in a greenfield repository with no existing Selenium Grid or legacy WebDriver adapters, supporting two browser engines creates dead weight.
- **Adopted architecture:** Add an explicit **HTTP + embedded JSON extractor** tier between structured APIs and static HTML parsing. Standardize solely on **Playwright** as the isolated, last-resort browser worker (with heavy media/analytics blocked). Drop Selenium from the greenfield baseline.

### Challenge 3 — Missing Core Domain Intelligence: *Particulier vs. Agence/Samsar* & Cross-Portal Deduplication

- **Original rule:** Deduplicated solely by `(source, normalized URL, crawl window)` and passed records directly from `Normalize -> Validate -> Publish`.
- **Why it was off:** In Tunisia, informal brokers (*samsara*) and small agencies routinely post under *"Particulier"* accounts to avoid professional portal fees, and real owners cross-post the same property across multiple portals or delete/re-post when lowering the price. URL-level deduplication misses both problems completely—causing paying agencies to call rival brokers or see duplicate leads.
- **Adopted architecture:** Insert two mandatory domain stages before publishing:
  - **Advertiser / Phone Ledger (`PARTICULIER` vs. `PRO_OR_SAMSAR`):** Aggregate historical posting behavior across normalized phone (`E.164`), platform seller ID / profile handle, shared image `pHash`, agency boilerplate phrases (*"frais de visite"*, *"commission"*, *"notre agence"*), and crowdsourced *"Signaler comme Samsar"* feedback from agencies.
  - **Cross-Portal Property Deduplication & Lifecycle Events:** Merge matching properties across portals and social channels (phone/handle match, delegation + surface + `S+N` room count + price band, image `pHash`) to emit actionable business events: `NEW_OWNER_LEAD`, `PRICE_DROP`, `RELISTED`, `STALE_UNSOLD`, and `REMOVED`.

### Challenge 4 — Premature Distributed-Systems Ceremony vs. Modular Monolith Reality

- **Original rule:** Mandated split SQL/broker writes with a transactional outbox and external object storage under *Storage and handoff*, even while recommending a single deployable application under *Scaling rules*.
- **Why it was off:** Combined across all Tunisian real-estate portals, daily volume is roughly **1,000–4,000 new or updated listings per day** (<3 listings/minute). Requiring a message broker, transactional outbox, and S3-compatible object store on Day 1 introduces significant operational overhead and debugging complexity for zero throughput benefit.
- **Adopted architecture:** Run everything inside **one PostgreSQL database** initially:
  - Job queues and recoverable worker leases via `SELECT ... FOR UPDATE SKIP LOCKED`.
  - Raw fetch artifacts stored compressed (`zstd`/`gzip`) with a **14–30 day TTL** for deterministic parser/classifier replay.
  - Queue identifiers (not large bodies) between logical modules. Split out object storage (S3/R2) or an external broker + transactional outbox only when measured DB contention or retention footprint justifies it.

### Challenge 5 — Assuming HTTP `304 Not Modified` & Static Raw HTML Hashing

- **Original rule:** Prescribed conditional HTTP requests (`304 Not Modified`) and content hashing of responses to prevent redundant work.
- **Why it was off:** Dynamic SSR/Next.js classifieds portals almost never honor `ETag`/`Last-Modified` (`304`) and inject dynamic ad slots, CSRF tokens, or timestamps on every render—meaning raw HTML hashes change on every request.
- **Adopted architecture:** Short-circuit redundant fetches at the **index-card level** using `(source, external_id, listed_price, updated_at)`. Hash **canonical extracted fields** (and listing photo `pHash` values) rather than raw HTML bytes.

### Challenge 6 — Hardcoded Java/Spring Boot + `jsoup` Assumption

- **Original rule:** Defaulted to `Spring Boot, PostgreSQL frontier, an HTTP client and jsoup`.
- **Why it was off:** While Java/Spring Boot is rock-solid for enterprise CRUD services, it carries higher baseline RAM overhead on budget VPS hosting and lacks a unified native ecosystem for unstructured multilingual NLP, LLM extraction, OCR, and perceptual image hashing—especially once social/unstructured listings enter scope.
- **Adopted architecture:** See **ADR-001** below for the full Python 3.12 vs. Java 21 evaluation and default choice.

### Challenge 7 — "Approved Sources Only" vs. Commercial B2B Privacy Compliance (`Loi organique n° 2004-63` / INPDP)

- **Original rule:** Stated "approved sources only" as a one-line scope note without specifying personal-data lifecycle controls.
- **Why it was off:** Indexing private individuals' phone numbers and property details into a commercial B2B SaaS tool triggers real privacy obligations under Tunisia's `Loi organique n° 2004-63` (INPDP). Relying on manual ad-hoc deletion does not protect tenants or owners.
- **Adopted architecture:** Build compliance into the publishing gate:
  - Maintain a **global "Do Not Contact" suppression list** (by `phone_e164` and `platform_seller_id` / handle) enforced across all tenant agencies.
  - **Auto-expire / archive leads** when the originating listing is removed or withdrawn.
  - Never bypass CAPTCHAs, auth walls, or phone-reveal gates; fall back gracefully to linking `source_url` when a contact number is protected.

---

## Challenge 8 — Facebook Marketplace & Facebook Groups: Reality Check & Architecture Impact

### Why Treating FB Marketplace & FB Groups Like Standard Crawlable Portals Fails

- **Platform rules & anti-bot enforcement:** Meta strictly prohibits unauthorized automated scraping and aggressively protects Marketplace and Groups with login walls, private-group membership gates, dynamic obfuscated GraphQL/DOM markup, behavioral checkpoints, and CAPTCHAs.
- **Hard security & compliance boundary:** This system **MUST NOT** use fake or automated accounts, bypass private-group membership controls, or circumvent login walls, checkpoints, or CAPTCHAs.
- **Operational reliability:** Even beyond compliance, tying paid agency SLAs to brittle unauthorized background Facebook scraping causes frequent total outages, banned sessions, and unmaintainable parser churn.

### Adopted Resilient & Compliant Facebook Ingestion Strategy

Decouple **how a social post enters the system** from **how it is parsed, classified, deduplicated, and delivered**:

1. **Path A — First-Party Owned Community & Bot Intake (Recommended Strategic Moat):**
   Operate owned Tunisian Facebook Page(s), moderated community groups, Lead Forms, or a WhatsApp intake bot (e.g., *"Vente & Location Particulier à Particulier Tunisie"*) where owners voluntarily submit properties for free buyer/renter visibility. Leads arrive cleanly via webhooks / official APIs with explicit consent—often *before* owners list on traditional portals.
2. **Path B — Human-in-the-Loop Assisted Clipper / Operator Paste (`/intake/clip`):**
   An internal operator or participating agency user copies/clips unstructured text, screenshots/photos, and URLs from public posts they legitimately view into a dedicated `/intake/clip` endpoint, feeding directly into the same extraction pipeline.
3. **Path C — Strict Circuit Breaker on Any Direct Public Fetch:**
   If any configured public endpoint returns a login wall, `403`, `429`, or checkpoint page, immediately pause that path and alert an operator—zero evasion retries or automatic escalation to headless browsers.

### 4 Core Pipeline Upgrades Required Specifically by FB-Style Social Listings

Because Facebook posts (whether from owned communities, lead forms, or operator clips) look completely different from structured portal pages, the pipeline adds four dedicated capabilities:

1. **Multilingual / Derja Unstructured Extraction Stage:**
   Parse free-form **French + Arabic + Tunisian Derja + Arabizi** text using deterministic regex/unit normalizers combined with schema-constrained LLM extraction (strictly cached in PostgreSQL by normalized-text `SHA-256` hash to minimize token cost). Crucially, normalize Tunisian colloquial currency units: e.g., `"320 مليون"` / `"320 malyoun"` (millimes-based slang) → `320,000 TND` for sales, versus `"1200 dt"` / `"1200 دينار"` monthly rent.
2. **Perceptual Image Hashing (`pHash` / `dHash`):**
   Owners and *samsara* frequently post identical photos on Facebook Marketplace/Groups, Tayara, and Mubawab with completely different wording or missing prices/phones. Compute `pHash`/`dHash` digests on listing images to detect cross-platform duplicates and link reposts.
3. **Selective OCR & Watermark Detection:**
   Social posts often omit phone numbers from text and embed them inside photos, or use spaced Arabic/Latin digits to evade filters. Run OCR selectively *only* when extracted text lacks a valid phone number or to spot agency watermarks/logos on images.
4. **Handle-Aware Advertiser Ledger (Not Phone-Only):**
   Many Facebook sellers write *"inbox / MP / خاص"* with no phone number. The Advertiser Ledger must index **`platform_seller_id` / profile handle** alongside `phone_e164` and shared photo `pHash`, so an informal *samsar* posting 10 apartments via *"inbox"* is still flagged and filtered out.

---

## ADR-001: Primary Stack Selection — Python 3.12 vs. Java 21 (Spring Boot)

**Status:** Accepted (Locked — `Python 3.12`).

### Context

`realescrape` is a low-QPS (<5 req/sec total across Tunisia), high-complexity **data extraction + NLP + image-dedup + entity-resolution** B2B SaaS platform, not a high-throughput transactional banking engine. Adding Facebook-style unstructured social listings (Derja/Arabizi/French/Arabic free text, photo `pHash`, selective OCR, LLM structured outputs) shifts engineering effort heavily toward parsing, AI/data tooling, and fast adapter iteration.

### Comparison

| Criterion | Python 3.12 (`FastAPI` stack) | Java 21 (`Spring Boot` stack) | Winner |
|---|---|---|---|
| **Portal adapter iteration speed** | Very fast hotfixes when portals change DOM/JSON (`httpx`, `selectolax`/`parsel`, concise dicts/Pydantic models) | Verbose DTOs, rebuild/redeploy cycles slower for frequent selector patches | **Python** |
| **Unstructured FB / Derja / Arabic NLP & LLM extraction** | First-class ecosystem (`Pydantic v2` structured outputs, native LLM SDKs, mature Arabic/French regex & NLP libraries) | Secondary SDK support; awkward glue code for LLM/NLP experimentation | **Python** |
| **Image `pHash`, OCR & *Anti-Samsar* entity resolution** | Native, battle-tested (`Pillow`, `ImageHash`, `OpenCV`, `PaddleOCR`/`Tesseract`, `rapidfuzz`, `scikit-learn`) | Weak/fragmented native bindings; teams typically add a Python sidecar anyway | **Python** |
| **Runtime concurrency vs. Tunisian crawl volume** | `asyncio` + `httpx` easily handles hundreds of concurrent HTTP requests (>50x Tunisia's <5 req/sec need) | Virtual threads / Netty outperform at extreme CPU/QPS scale (unnecessary here) | **Tie** *(ample headroom)* |
| **VPS RAM footprint & hosting cost** | Lightweight API + worker processes (~150–400 MB baseline + DB + optional Playwright) | Higher JVM baseline RAM per service (typically 512 MB–1+ GB before Playwright) | **Python** |
| **Multi-tenant SaaS backend & type safety** | Strong with Python 3.12 typing + `Pydantic v2` + `SQLAlchemy 2.0` + `mypy`/`ruff` | Best-in-class compile-time safety, mature Spring Security/enterprise tooling | **Java** *(marginal)* |
| **Operational simplicity (1 language vs. 2)** | **1 language** covers ingestion, NLP, OCR, `pHash`, API, and billing | Likely forces **2 runtimes** (Java API + Python AI/OCR/vision worker) | **Python** |

### Decision

Adopt **Python 3.12** as the single-language modular monolith default:

- **Web/API:** `FastAPI` + `Pydantic v2`
- **Persistence & Queue:** `PostgreSQL` + `SQLAlchemy 2.0` + `Alembic` (`SELECT ... FOR UPDATE SKIP LOCKED` leases)
- **HTTP & Parsing:** `httpx` + `selectolax` / `parsel` (embedded JSON extractors first, CSS selectors second)
- **Browser Rendering (only where required):** isolated `Playwright` worker
- **Unstructured Extraction & Vision:** hash-cached structured LLM client + `Pillow` / `ImageHash` + selective OCR + `rapidfuzz`

### Exception Condition

Choose **Java 21 + Spring Boot** *only* if the founding engineering team is exclusively proficient in Java and wants faster Day-1 progress on auth/CRUD/SaaS plumbing—accepting that NLP, OCR, and `pHash` tasks will likely require either invoking external APIs or adding a small Python worker sidecar later.

---

## ADR-002: Database Selection — Pure NoSQL (e.g., MongoDB) vs. Hybrid Relational + Document (`PostgreSQL 16+` + `JSONB`)

**Status:** Accepted (Locked — `PostgreSQL 16+` with `JSONB`).

### Why Pure NoSQL Feels Appealing at First

Scraped raw payloads from Tayara, Mubawab, Menzili, Afariat, and LLM-extracted Facebook/Derja posts have heterogeneous schemas, and different property types carry different attributes:

- Apartments: `floor`, `elevator`, `syndic`, `parking_box`, `orientation`.
- Land / farms: `hectares`, `wells`, `zoning`, `road_access`, `titre_bleu`.
- Villas / commercial: `pool`, `garden_m2`, `frontage_m`, `fond_de_commerce`.

That schema variety makes a document database (e.g., MongoDB) feel like the natural default at first glance.

### Why Pure NoSQL Is Off for `realescrape` (6 Concrete Reasons)

1. **`PostgreSQL + JSONB` already gives 100% of NoSQL's schema-free flexibility — without silent type drift:**
   Store dynamic per-portal payloads and variable property traits in `JSONB` columns indexed with `GIN` (zero migrations when a portal adds a new field or a new property subtype appears). At the same time, enforce strict types (`NUMERIC(12,2)` for TND prices, `TIMESTAMPTZ`, `CHECK` constraints, foreign keys) on canonical search fields so bugs like `"320000"` (string) vs. `320000` (number) never silently corrupt search filters or neighborhood price/m² medians.
2. **Your core moat is a relational entity-resolution graph & multi-tenant joins:**
   The core domain is deeply connected: `advertisers` (1:N) `contact_identities` (`phone_e164` / social handles) (1:N) `source_listings` (N:1) `canonical_properties` (1:N) `listing_photos (pHash)` & `lifecycle_events` (`PRICE_DROP`, `RELISTED`), joined against per-agency CRM pipeline states (`À appeler`, `RDV`, `Mandat`, `Signaler Samsar`) and global `WHERE NOT EXISTS` **INPDP Do-Not-Contact** suppression checks. In MongoDB, embedding hits multi-tenant document contention and size limits, while normalizing across 7+ collections forces slower `$lookup` pipelines without foreign-key integrity guarantees.
3. **Broker-free concurrent job queue & atomic rate gates (`SELECT ... FOR UPDATE SKIP LOCKED`):**
   PostgreSQL lets multiple workers claim *batches* of crawl jobs safely with zero duplicates and commit `job ack + advertiser ledger update + property merge + alert event` in one fast ACID transaction. MongoDB's `findOneAndUpdate` only claims a single document per round-trip and carries heavier multi-collection transaction overhead—typically pushing teams to deploy Redis or RabbitMQ anyway.
4. **Built-in domain superpowers (no extra specialized stores):**
   - `bit(64)` Hamming-distance `pHash` photo dedup natively in SQL: `bit_count(phash # query_phash) <= 5`.
   - `pg_trgm` fuzzy matching for bilingual French/Arabic/Derja delegation & street names.
   - `PERCENTILE_CONT(0.5)` for real-time neighborhood price/m² median comps.
   - `PostGIS` when adding map radius/polygon search later.
5. **Multi-tenant SaaS & subscription integrity:**
   Governorate/delegation territory entitlements, team seats, audit logs, and billing invoices belong in an ACID relational store (with optional Row-Level Security).
6. **Operational simplicity & Tunisian write volume:**
   Pure NoSQL write-sharding shines at 50,000+ independent document writes/second across clusters. Combined across all Tunisian real-estate portals, volume is **~1,000–4,000 listing writes/day (<0.05 writes/sec)**. Running **one** `PostgreSQL 16+` instance instead of `MongoDB + Redis + SQL/PostGIS` sharply cuts VPS RAM, backups, and operational complexity.

### Recommended Hybrid Schema Pattern

Use typed relational columns for identity, filtering, sorting, entity resolution, and integrity—plus `JSONB` (`GIN`-indexed) for heterogeneous document fields:

```sql
CREATE TABLE canonical_properties (
    id              UUID PRIMARY KEY,
    advertiser_id   UUID NOT NULL REFERENCES advertisers(id),
    transaction     TEXT NOT NULL CHECK (transaction IN ('SALE', 'RENT', 'SHORT_RENT')),
    property_type   TEXT NOT NULL,
    governorate     TEXT NOT NULL,
    delegation      TEXT,
    price_tnd       NUMERIC(12, 2),
    surface_m2      NUMERIC(8, 2),
    rooms_code      TEXT,               -- e.g., 'S+2'
    status          TEXT NOT NULL,      -- ACTIVE, STALE, REMOVED, QUARANTINED
    attributes      JSONB NOT NULL DEFAULT '{}'::jsonb,   -- flexible doc traits (elevator, titre_bleu, pool...)
    raw_extracted   JSONB NOT NULL DEFAULT '{}'::jsonb,   -- latest normalized source/LLM payload
    first_seen_at   TIMESTAMPTZ NOT NULL,
    last_seen_at    TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_properties_attributes_gin ON canonical_properties USING GIN (attributes);
```

### Decision

Adopt **`PostgreSQL 16+` with `JSONB`** as the single primary database for V1:

- Typed relational tables + foreign keys + `CHECK` constraints for canonical entities, advertiser ledger, multi-tenant CRM workflow, INPDP global suppression, and billing.
- `GIN`-indexed `JSONB` columns for heterogeneous per-portal payloads and variable property-type attributes.
- Built-in `SELECT ... FOR UPDATE SKIP LOCKED` job queue/leases, `bit(64)` Hamming-distance `pHash` matching, `pg_trgm`, `PERCENTILE_CONT`, and optional `PostGIS` — with no Redis, RabbitMQ, or MongoDB required on Day 1.

