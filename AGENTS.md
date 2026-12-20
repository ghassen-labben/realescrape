# AGENTS.md — Real Estate FSBO/FRBO ("Pige Immobilière") System Architecture

Scope: system design for permitted public real-estate portals, first-party intake channels, and human-assisted social clip ingestion. MUST is mandatory; SHOULD is the default unless an ADR in `docs/ARCHITECTURE_CHALLENGES.md` explains the exception.

MUST NEVER bypass login walls, private-group access controls, CAPTCHAs, or anti-bot challenges, and MUST NEVER use fake or automated accounts to evade platform restrictions.

## Reference architecture

```text
Portal seeds (Index pollers) / First-party webhooks / Assisted social clip intake
    -> Scheduler (INDEX_POLL + DETAIL_FETCH + STALE_CHECK) -> PostgreSQL frontier & rate gate
    -> HTTP fetcher (API / Embedded JSON / HTML) OR isolated Playwright worker
    -> Compressed raw artifact store (TTL-retained) -> Source adapter
    -> Unstructured extractor (FR/AR/Derja/Arabizi NLP + hash-cached LLM + image pHash/OCR)
    -> Normalize (TND vs. millimes/"malyoun", S+N rooms, governorate/delegation)
    -> Advertiser ledger (Particulier vs. Agence/Samsar classifier)
    -> Cross-portal property deduplication & lifecycle event engine
    -> Validate & privacy gate (INPDP opt-out suppression) -> Publish or quarantine
```

Keep transport, extraction, entity resolution, and publishing separate so parsers and classifiers can be replayed deterministically from retained artifacts without re-fetching sources.

## Fetcher & ingestion decision

| Source shape | Default path | Why |
|---|---|---|
| First-party form/bot, webhook, or human-assisted clip | Direct API/webhook intake + schema/unstructured parser | Zero scraping fragility; 100% consented or human-verified input. |
| Approved/public API, feed, or JSON search endpoint | HTTP + JSON schema parser | Fastest, lowest-bandwidth structured contract. |
| Initial HTTP response embeds hydration JSON (`__NEXT_DATA__`, RSC, JSON-LD) | HTTP + embedded JSON extractor | More resilient to CSS redesigns than HTML selectors; zero browser RAM. |
| Required fields present in initial static HTML | HTTP + fast HTML parser (`selectolax`/`parsel`) | No browser process, session lifecycle, or subrequests. |
| Required fields appear only after permitted client-side JS | Isolated Playwright browser worker (block heavy media/analytics) | Render only sources confirmed to require JS; no Selenium in greenfield. |
| Login-walled or anti-bot gated social surfaces (e.g., FB Groups / Marketplace) | First-party FB Page/Lead/WhatsApp intake OR human-assisted clip tool | MUST NOT bypass auth walls, private groups, checkpoints, or CAPTCHAs. |

MUST select the ingestion strategy explicitly per source. Never turn a `403`, `429`, login wall, or checkpoint into an automatic switch to browser mode or evasion retry. Scope, SSRF egress blocks, concurrency, time, and byte limits apply to all HTTP and browser requests.

## Component and data contracts

- **Scheduler/frontier:** MUST persist work in PostgreSQL and enforce shared per-source rate limits and budgets. Schedule two distinct portal loops: (1) high-frequency `INDEX_POLL` sorted by newest with `stop-on-known-watermark` early pagination exit, and (2) `DETAIL_FETCH` queued only when `(source, external_id, listed_price, updated_at)` is new or changed, plus low-frequency `STALE_CHECK` revisits to detect removals.
- **Fetch workers:** MUST return a common artifact contract: job ID, source, job type, requested/final URL, HTTP status, timestamp, content type, fetch mode, and compressed body reference. Revalidate redirects and block private/loopback/cloud-metadata IP ranges. Deduplicate via index-card watermarks and canonical extracted-field hashes rather than assuming dynamic portals honor HTTP `304` or static raw-HTML hashes.
- **Storage and handoff:** MUST use a single PostgreSQL 16+ database (using typed relational tables for canonical entities/queues plus `JSONB` with `GIN` indexes for schema-free per-portal and property-type attributes — see `docs/ARCHITECTURE_CHALLENGES.md` ADR-002), `SELECT ... FOR UPDATE SKIP LOCKED` recoverable leases, and `zstd`/`gzip`-compressed raw artifacts (14–30 day TTL for replay). Queue identifiers, never large payloads, across module boundaries. Add external object storage (S3/R2) or an external broker + transactional outbox only when measured DB contention or retention size justifies splitting storage.
- **Adapters & unstructured extractors:** MUST accept stored artifacts and emit typed candidate listings without performing network calls (except hash-cached LLM calls in a dedicated unstructured-extraction worker). Version adapters and prompts. For unstructured social/free-text posts (French, Arabic, Tunisian Derja, Arabizi), normalize colloquial units (e.g., Tunisian `"malyoun"`/millimes to `TND`), compute perceptual image hashes (`pHash`) across listing photos, and run OCR only when text lacks phone/agency watermark signals.
- **Advertiser ledger & entity resolution:** MUST classify `PARTICULIER` vs. `PRO_OR_SAMSAR` before publishing by aggregating historical activity across normalized phone (`E.164`), platform seller ID / profile handle (essential for *"inbox-only"* social posts without phone numbers), shared photo `pHash`, agency boilerplate phrases, and crowdsourced agent flags. Merge duplicate properties across portals/social channels to emit lifecycle events (`NEW_OWNER_LEAD`, `PRICE_DROP`, `RELISTED`, `STALE_UNSOLD`, `REMOVED`).
- **Validation, privacy & publishing:** MUST enforce Tunisian `Loi organique n° 2004-63` (INPDP) controls: maintain a global "Do Not Contact" suppression list (phone and seller handle) enforced across all tenant agencies, expire/archive leads when source ads are removed, quarantine price/surface outliers, and use idempotent upserts that prevent late jobs from overwriting newer state.

## Failure, scaling & verification rules

- MUST use recoverable leases, jittered exponential backoff on transient `5xx`/network errors, `Retry-After` source cooldowns on `429`, and immediate path pause + operator alert on `403`, login walls, or checkpoint responses. Replay parser/classifier fixes from retained artifacts.
- MUST measure lead detection latency, *faux-particulier* leak rate, cross-portal dedup merge rate, oldest ready job age, per-source error/throttle rates, unstructured extraction cost per lead, and Playwright memory.
- MUST build as one deployable modular monolith in **Python 3.12** (`FastAPI`, `PostgreSQL 16+` + `JSONB`, `SQLAlchemy 2.0`/`Alembic`, `httpx`, `Pydantic v2`, `selectolax`/`parsel`, isolated `Playwright` worker only if needed) — see `docs/ARCHITECTURE_CHALLENGES.md` (ADR-001 locked; ADR-002 locked).
- MUST design for deterministic verification: test every portal adapter and Derja/French unstructured extractor against saved offline fixtures, test *anti-samsar* precision/recall, simulate lease expiry and duplicate delivery, verify SSRF/egress blocks, and test per-source pause/kill switches offline.
