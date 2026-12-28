from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import date
from pathlib import Path
import anthropic
import yaml

from jobscout.adapters.base import JobAdapter, JobScoutAdapterError
from jobscout.adapters.freelancermap import FreelancermapAdapter
from jobscout.config import get_config
from jobscout.delivery.email_sender import send_digest
from jobscout.delivery.formatter import format_digest
from jobscout.delivery.writer import write_digest
from jobscout.evaluation.evaluator import JobScoutEvaluationError, evaluate_jobs
from jobscout.filters.dedup import deduplicate_listings
from jobscout.filters.hard_filter import apply_hard_filter
from jobscout.models import FeedbackEntry, JobListing, ScoredJob
from jobscout.ranking.embedder import ProfileEmbedder
from jobscout.ranking.scorer import rank_jobs
from jobscout.storage.db import JobDatabase

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Feedback helpers
# ---------------------------------------------------------------------------

def _run_review(review_date: date) -> None:
    """Interactively label jobs from a given date and write feedback to yaml + DB."""
    config = get_config()
    feedback_path = config.feedback_path

    with JobDatabase(config.db_path) as db:
        jobs = db.get_unreviewed_for_digest(review_date)
        if not jobs:
            print(f"No digest jobs recorded for {review_date.isoformat()}.")
            print("Either no jobs met the score threshold, or this date predates digest tracking.")
            return

        print(f"\nReviewing {len(jobs)} job(s) from {review_date.isoformat()}.")
        print("Labels: [a]pplied  [r]ejected  [i]nterested  [s]kip\n")

        status_map = {"a": "applied", "r": "rejected", "i": "interested", "s": "skipped"}
        yaml_entries: list[dict] = []
        all_entries: list[FeedbackEntry] = []

        for idx, (job_id, source, title, company) in enumerate(jobs, start=1):
            label_str = f"{title} - {company}" if company else title
            while True:
                raw = input(f"{idx}. {label_str}\n   [a/r/i/s]: ").strip().lower()
                if raw in ("a", "r", "i", "s"):
                    break
                print("   Please enter a, r, i, or s.")

            status = status_map[raw]
            entry = FeedbackEntry(id=job_id, source=source, status=status)
            all_entries.append(entry)
            if status != "skipped":
                yaml_entries.append({"id": job_id, "source": source, "status": status})

        # Write a/r/i entries to feedback.yaml
        if yaml_entries:
            try:
                existing = yaml.safe_load(feedback_path.read_text(encoding="utf-8")) or []
            except FileNotFoundError:
                existing = []
            feedback_path.write_text(
                yaml.dump(existing + yaml_entries, default_flow_style=False, allow_unicode=True),
                encoding="utf-8",
            )

        # Upsert all (including skipped) to DB
        db.upsert_feedback(all_entries)

    labeled = sum(1 for e in all_entries if e.status != "skipped")
    skipped = len(all_entries) - labeled
    print(f"\nDone: {labeled} labeled, {skipped} skipped.")


def _sync_feedback(db: "JobDatabase", feedback_path: Path) -> None:
    """Load feedback.yaml and upsert entries into DB. No-op if file is absent."""
    try:
        # Written utf-8 above with allow_unicode=True, so it must be read utf-8 too.
        # Today's payload is {id, source, status} — all ASCII, so nothing here would
        # actually mis-decode under cp1252. Pinning the encoding is what keeps that
        # true by construction rather than by luck, and what makes the schema safe to
        # widen to a non-ASCII field later (#55, #59).
        with feedback_path.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f) or []
    except FileNotFoundError:
        logger.info("No feedback file found at %s - skipping", feedback_path)
        return
    entries: list[FeedbackEntry] = []
    for item in raw:
        try:
            entries.append(FeedbackEntry.model_validate(item))
        except Exception as exc:
            logger.warning("Skipping invalid feedback entry %s: %s", item, exc)
    db.upsert_feedback(entries)
    logger.info("Feedback synced: %d entries", len(entries))


# All registered adapters run on every pipeline execution.
#
# One entry, and that is the whole roster rather than a starting point: the source
# landscape closed with freelancermap as the only viable DACH source, so this
# adapter *is* the corpus. The three FTE adapters (adzuna, jsearch, jobspy) were
# deleted with the contract-model pivot and are recoverable from git history if a
# text-only source ever needs a reference. Add a new adapter here.
_ADAPTER_REGISTRY: dict[str, type[JobAdapter]] = {
    "freelancermap": FreelancermapAdapter,
}


# Ceiling on listings kept per adapter. Must stay above the most the source can
# return in one run, or the adapter truncates and the dropped rows are whichever
# queries ran LAST — so appending a query silently costs coverage instead of
# adding it. freelancermap's ceiling is `freelancermap_max_requests` (10) x the 22
# rows the anonymous view returns per query = 220; 250 clears that with headroom.
# Tie any change to that product, not to the union a particular day happens to
# yield: at 100 the nine configured queries already overran it by 32 rows.
DEFAULT_MAX_RESULTS = 250


async def run_pipeline(
    dry_run: bool = False,
    max_results: int = DEFAULT_MAX_RESULTS,
    since: date | None = None,
) -> list[ScoredJob]:
    """Run the full pipeline: fetch → deduplicate → filter.

    Args:
        dry_run: If True, skip all database writes.
        max_results: Maximum listings to fetch per adapter.
        since: If provided, only keep listings posted on or after this date.

    Returns:
        Filtered job listings ready for ranking.

    Raises:
        JobScoutEvaluationError: Jobs were sent for evaluation and none was scored.
    """
    config = get_config()
    feedback_path = config.feedback_path

    # ------------------------------------------------------------------
    # Ingest — all registered adapters fetched concurrently.
    # To add/remove a source: update _ADAPTER_REGISTRY.
    #
    # `gather` without return_exceptions=True is deliberate on a single-source
    # roster: if the one adapter reports its source is broken, the corpus is
    # broken and so is the run. Revisit if a second adapter ever lands.
    # ------------------------------------------------------------------
    if since is not None:
        logger.info("Running with --since %s - filtering to jobs posted on or after that date", since)

    async def _fetch(adapter_cls) -> list[JobListing]:
        try:
            return await adapter_cls(config).fetch(max_results=max_results, since=since)
        except JobScoutAdapterError as exc:
            logger.warning("%s failed - skipping: %s", adapter_cls.__name__, exc)
            return []

    results = await asyncio.gather(*(_fetch(cls) for cls in _ADAPTER_REGISTRY.values()))
    all_jobs: list[JobListing] = [job for batch in results for job in batch]

    # ------------------------------------------------------------------
    # Deduplicate + feedback filter (skip on dry-run)
    # ------------------------------------------------------------------
    embedder = ProfileEmbedder()
    newly_seen: list[JobListing] = []

    if dry_run:
        actionable = all_jobs
        feedback_docs: list[str] = []
        logger.info("Dry-run: skipping deduplication and feedback filter (%d jobs)", len(actionable))
    else:
        with JobDatabase(config.db_path) as db:
            _sync_feedback(db, feedback_path)
            newly_seen = db.filter_unseen(all_jobs, max_attempts=config.max_evaluation_attempts)
            # Before evaluation, not after: get_interested_descriptions below reads the
            # text of these rows. A run that scores nothing takes them back out.
            db.mark_seen_bulk(newly_seen)
            unseen = deduplicate_listings(newly_seen)
            actionable = db.filter_feedback(unseen)
            feedback_docs = db.get_interested_descriptions()

    if feedback_docs:
        logger.info("Feedback centroid: %d interested job(s) loaded", len(feedback_docs))

    # ------------------------------------------------------------------
    # Hard filter + rank
    # ------------------------------------------------------------------
    filtered = apply_hard_filter(actionable, config.profile)
    ranked = rank_jobs(
        filtered, config.profile, embedder,
        feedback_docs=feedback_docs,
        feedback_weight=config.feedback_weight,
    )

    # ------------------------------------------------------------------
    # LLM evaluate — top_n ranked jobs only. A rank cut bounds cost; there is
    # deliberately no absolute cosine floor (it was scale-coupled and went stale on
    # every model swap). The emailed digest is still quality-gated downstream by
    # email_min_score (the written markdown archive keeps every evaluated job).
    # ------------------------------------------------------------------
    client = anthropic.AsyncAnthropic(api_key=config.anthropic_api_key)
    evaluated = await evaluate_jobs(
        ranked,
        config.profile,
        client,
        config.llm_model,
        top_n=config.top_n,
        reeval_below=config.reeval_below,
        temperature=config.llm_temperature,
    )

    # Checked before delivery, so a failed re-run cannot overwrite the digest an earlier
    # run wrote today. An empty pool is a quiet day, not a failure.
    scored = [job for job in evaluated if job.evaluation is not None]
    unscored = [job for job in evaluated if job.evaluation is None]
    if evaluated and not scored:
        if not dry_run:
            with JobDatabase(config.db_path) as db:
                db.forget_seen(newly_seen)
        raise JobScoutEvaluationError(
            f"All {len(evaluated)} evaluations failed - no digest written. "
            "See the 'Evaluation failed' warnings above for the cause."
        )

    # Only here, past the raise: a run that scores nothing says something is broken, not
    # that these listings are, so it does not use up one of their attempts.
    if not dry_run:
        with JobDatabase(config.db_path) as db:
            db.record_evaluation_results(
                [job.listing for job in scored],
                [job.listing for job in unscored],
                max_attempts=config.max_evaluation_attempts,
            )

    # ------------------------------------------------------------------
    # Deliver
    # ------------------------------------------------------------------
    run_date = date.today()
    digest = format_digest(evaluated, run_date)
    write_digest(digest, config.digests_dir, run_date)
    if not dry_run:
        min_score = config.profile.email_min_score
        email_jobs = [j for j in evaluated if j.evaluation and j.evaluation.match_score >= min_score]
        with JobDatabase(config.db_path) as db:
            db.mark_in_digest([(j.listing.id, j.listing.source) for j in email_jobs], run_date)
        if email_jobs:
            # Unscored listings ride along but never trigger an email. CI throws the
            # written digest away, so this is the only copy a reader gets there.
            email_digest = format_digest([*email_jobs, *unscored], run_date)
            await send_digest(email_digest, config, run_date)
        else:
            logger.info("Email skipped - no jobs scored >= %d/10", min_score)

    logger.info("Pipeline complete - %d of %d jobs scored", len(scored), len(evaluated))
    return evaluated


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _force_utf8_streams() -> None:
    """Make stdout/stderr encode UTF-8, whatever the ambient console codepage is.

    A legacy 8-bit codepage on these streams raises `UnicodeEncodeError` mid-write on
    any character it cannot map: `→` under cp1252 (redirected stdout on Western
    Windows), `—` and `–` as well under cp850/cp437, everything non-ASCII under a
    POSIX locale. Keeping our own literals ASCII (#61) is not enough on its own: the
    review prompt interpolates job titles and the logs interpolate query names, and
    freelancermap is a German board, so `Softwareentwickler für ...` reaches the same
    stream from data we do not control. Pinning the encoding is what makes that safe
    by construction rather than by luck.

    Call before `_parse_args()` — argparse writes `--help` and usage errors itself.

    `reconfigure` exists on `TextIOWrapper` only; under pytest's capture (or any
    harness that swaps the stream) it may be absent, hence the guard.
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="JobScout pipeline")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch, deduplicate, and filter, but skip all DB writes.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG logging.",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=DEFAULT_MAX_RESULTS,
        metavar="N",
        help=f"Maximum listings to fetch per adapter (default: {DEFAULT_MAX_RESULTS}).",
    )
    parser.add_argument(
        "--apply-feedback",
        action="store_true",
        help="Sync feedback.yaml to DB and exit without running the pipeline.",
    )
    parser.add_argument(
        "--since",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        default=None,
        help="Only include jobs posted on or after this date (e.g. 2026-03-21).",
    )
    parser.add_argument(
        "--review",
        nargs="?",
        const="today",
        metavar="YYYY-MM-DD",
        help="Interactively label jobs from a given date (default: today).",
    )
    return parser.parse_args()


def main() -> None:
    """Entry point for both `python -m jobscout.run` and the installed `jobscout` command.

    This body used to live inline under `if __name__ == "__main__"`, which left
    `[project.scripts] jobscout = "jobscout.run:main"` in pyproject pointing at a name
    that did not exist — an installed run failed at import, and would have skipped the
    UTF-8 pin even if it had not. Both halves of that are why the pin belongs *here*
    rather than in the `__main__` block: an installed run never executes that block, so
    a pin placed there ships disabled for exactly the users who installed the package
    the declared way (#64).
    """
    _force_utf8_streams()
    args = _parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )

    if args.apply_feedback:
        cfg = get_config()
        with JobDatabase(cfg.db_path) as db:
            _sync_feedback(db, cfg.feedback_path)
    elif args.review is not None:
        review_date = date.today() if args.review == "today" else date.fromisoformat(args.review)
        _run_review(review_date)
    else:
        asyncio.run(run_pipeline(dry_run=args.dry_run, max_results=args.max_results, since=args.since))


if __name__ == "__main__":
    main()
