from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import asdict

import uvicorn

from realescrape.adapters.registry import ALL_PORTAL_SOURCES
from realescrape.api.app import create_app
from realescrape.config import get_settings
from realescrape.db.models import RawArtifact
from realescrape.db.session import create_db_engine, create_session_factory
from realescrape.pipeline.orchestrator import (
    process_listing_artifact,
    process_portal_index_artifact,
)
from realescrape.worker.portal_poller import PortalPollerWorker
from realescrape.worker.tayara_poller import TayaraPollerWorker


def _parse_sources(raw: str) -> list[str]:
    cleaned = raw.strip().lower()
    if cleaned in {"", "all"}:
        return list(ALL_PORTAL_SOURCES)
    sources = [s.strip() for s in cleaned.split(",") if s.strip()]
    unknown = [s for s in sources if s not in ALL_PORTAL_SOURCES]
    if unknown:
        raise ValueError(
            f"Unknown portal source(s): {', '.join(unknown)}. "
            f"Allowed: all, {', '.join(ALL_PORTAL_SOURCES)}"
        )
    return list(dict.fromkeys(sources))


def _add_poll_args(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    mode.add_argument("--loop", action="store_true", help="Poll continuously until signaled")
    parser.add_argument("--interval-seconds", type=int, default=300)
    parser.add_argument("--max-pages", type=int, default=1)
    parser.add_argument("--max-details", type=int, default=10)
    parser.add_argument(
        "--max-jobs",
        type=int,
        default=None,
        help="Max jobs per cycle (default: auto per source)",
    )
    parser.add_argument("--min-interval-ms", type=int, default=None)
    parser.add_argument("--no-stale-checks", action="store_true")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Ignore page-1 watermark to scan older pages while skipping unchanged ads",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="realescrape",
        description="Tunisian real-estate FSBO/FRBO (Pige Immobiliere) CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    poll_all = sub.add_parser(
        "poll",
        help="Run the multi-portal frontier poller across open Tunisian portals",
    )
    poll_all.add_argument(
        "--sources",
        default="all",
        help=f"Comma-separated sources or 'all' ({', '.join(ALL_PORTAL_SOURCES)})",
    )
    _add_poll_args(poll_all)

    poll_tayara = sub.add_parser("poll-tayara", help="Run the live Tayara frontier poller")
    _add_poll_args(poll_tayara)

    replay = sub.add_parser(
        "replay-artifact", help="Replay a stored RawArtifact offline without network calls"
    )
    replay.add_argument("artifact_id", type=uuid.UUID)

    serve = sub.add_parser("serve", help="Run the FastAPI HTTP server")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "serve":
        uvicorn.run(create_app(settings=settings), host=args.host, port=args.port)
        return 0

    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)

    if args.command in {"poll", "poll-tayara"}:
        if args.command == "poll":
            try:
                sources = _parse_sources(args.sources)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            worker: PortalPollerWorker = PortalPollerWorker(
                session_factory,
                sources=sources,
                settings=settings,
            )
        else:
            worker = TayaraPollerWorker(session_factory, settings=settings)

        effective_max_jobs = (
            args.max_jobs
            if args.max_jobs is not None
            else (len(worker.sources) * (args.max_pages + args.max_details + 15))
        )
        if args.loop:
            worker.run_forever(
                interval_seconds=args.interval_seconds,
                max_pages=args.max_pages,
                max_detail_jobs=args.max_details,
                max_jobs=effective_max_jobs,
                min_interval_ms=args.min_interval_ms,
                include_stale_checks=not args.no_stale_checks,
                backfill_first_cycle=args.backfill,
            )
            return 0
        summary = worker.run_poll_cycle(
            max_pages=args.max_pages,
            max_detail_jobs=args.max_details,
            max_jobs=effective_max_jobs,
            min_interval_ms=args.min_interval_ms,
            include_stale_checks=not args.no_stale_checks,
            ignore_watermark=args.backfill,
        )
        print(json.dumps(asdict(summary), ensure_ascii=False, indent=2))
        return 0

    if args.command == "replay-artifact":
        with session_factory() as session:
            artifact = session.get(RawArtifact, args.artifact_id)
            if artifact is None:
                print(f"Artifact not found: {args.artifact_id}", file=sys.stderr)
                return 1
            if artifact.job_type == "INDEX_POLL":
                idx_res = process_portal_index_artifact(session, artifact)
                session.commit()
                print(json.dumps(asdict(idx_res), ensure_ascii=False, indent=2))
            else:
                pipe_res = process_listing_artifact(
                    session,
                    artifact,
                    samsar_score_threshold=settings.samsar_score_threshold,
                )
                session.commit()
                print(
                    json.dumps(
                        {
                            "artifact_id": str(artifact.id),
                            "canonical_property_id": str(pipe_res.canonical_property.id),
                            "status": pipe_res.canonical_property.status,
                            "advertiser_classification": pipe_res.advertiser.classification,
                            "events_emitted": pipe_res.events_emitted,
                            "merged_cross_portal": pipe_res.merged_cross_portal,
                            "stale_skipped": pipe_res.stale_skipped,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
