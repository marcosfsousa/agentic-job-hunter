"""Tests for how run.py's `run_pipeline` handles failed evaluations (#166, #171).

Ingest, ranking, evaluation and email are replaced at run.py's import site. The
database and the digest file are real, in tmp_path, because they are what a failed
run must leave intact.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from jobscout import run
from jobscout.evaluation.evaluator import JobScoutEvaluationError
from jobscout.models import EvaluationResult, JobListing, ScoredJob
from jobscout.storage.db import JobDatabase


def _listing(id: str) -> JobListing:
    return JobListing(
        id=id,
        source="test",
        title=f"ML Engineer {id}",
        company="Test GmbH",
        description="Build LLM pipelines.",
        location="Berlin, Germany",
        remote_percentage=100,
        url=f"https://example.com/job/{id}",
        posted_date=datetime(2026, 3, 20, 9, 0, 0),
        fetched_at=datetime(2026, 3, 20, 12, 0, 0),
        raw_data={},
    )


def _scored(listing: JobListing) -> ScoredJob:
    evaluation = EvaluationResult(
        match_score=8, matching_skills=["RAG"], gaps=[], explanation="Good fit."
    )
    return ScoredJob(
        listing=listing, embedding_score=0.5, llm_score=0.8, final_score=0.8,
        evaluation=evaluation,
    )


def _unscored(listing: JobListing) -> ScoredJob:
    return ScoredJob(listing=listing, embedding_score=0.5)


@pytest.fixture
def pipeline(monkeypatch, tmp_path) -> SimpleNamespace:
    """Two ingested listings, "a" and "b". A test sets `evaluated` to what came back."""
    state = SimpleNamespace(
        listings=[_listing("a"), _listing("b")],
        evaluated=[],
        pool=[],  # ids the last run sent for evaluation
        emails=[],
        db_path=tmp_path / "jobscout.db",
        digest=tmp_path / "digests" / f"{date.today().isoformat()}.md",
    )
    config = SimpleNamespace(
        profile=SimpleNamespace(email_min_score=5),
        feedback_path=tmp_path / "feedback.yaml",
        db_path=state.db_path,
        digests_dir=tmp_path / "digests",
        feedback_weight=0.2,
        anthropic_api_key="test-key",
        llm_model="mock-model",
        top_n=25,
        max_evaluation_attempts=3,
        reeval_below=4,
        llm_temperature=0.0,
    )

    class _Adapter:
        def __init__(self, _config) -> None:
            pass

        async def fetch(self, max_results, since=None) -> list[JobListing]:
            return state.listings

    async def _evaluate(jobs, *_args, **_kwargs) -> list[ScoredJob]:
        state.pool = [j.listing.id for j in jobs]
        return state.evaluated

    async def _send(digest, *_args) -> None:
        state.emails.append(digest)

    monkeypatch.setattr(run, "get_config", lambda: config)
    monkeypatch.setattr(run, "_ADAPTER_REGISTRY", {"test": _Adapter})
    monkeypatch.setattr(run, "ProfileEmbedder", lambda: None)
    monkeypatch.setattr(run, "apply_hard_filter", lambda jobs, _profile: jobs)
    monkeypatch.setattr(run, "rank_jobs", lambda jobs, *_a, **_k: [_unscored(j) for j in jobs])
    monkeypatch.setattr(run, "evaluate_jobs", _evaluate)
    monkeypatch.setattr(run, "send_digest", _send)
    return state


def _unseen_ids(db_path: Path, listings: list[JobListing]) -> list[str]:
    with JobDatabase(db_path) as db:
        return [j.id for j in db.filter_unseen(listings)]


async def test_total_failure_raises_and_leaves_this_runs_listings_unseen(pipeline):
    earlier = _listing("earlier")
    with JobDatabase(pipeline.db_path) as db:
        db.mark_seen_bulk([earlier])
    pipeline.listings.append(earlier)
    pipeline.evaluated = [_unscored(_listing("a")), _unscored(_listing("b"))]

    with pytest.raises(JobScoutEvaluationError, match="All 2 evaluations failed"):
        await run.run_pipeline()

    # "earlier" was seen before this run and must stay seen.
    assert _unseen_ids(pipeline.db_path, pipeline.listings) == ["a", "b"]
    assert pipeline.emails == []


async def test_total_failure_keeps_a_digest_already_written_today(pipeline):
    pipeline.digest.parent.mkdir()
    pipeline.digest.write_text("earlier digest", encoding="utf-8")
    pipeline.evaluated = [_unscored(_listing("a"))]

    with pytest.raises(JobScoutEvaluationError):
        await run.run_pipeline()

    assert pipeline.digest.read_text(encoding="utf-8") == "earlier digest"


async def test_total_failure_in_a_dry_run_raises_without_touching_the_database(pipeline):
    pipeline.evaluated = [_unscored(_listing("a"))]

    with pytest.raises(JobScoutEvaluationError):
        await run.run_pipeline(dry_run=True)

    assert not pipeline.db_path.exists()


async def test_partial_failure_still_delivers(pipeline, caplog):
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]

    with caplog.at_level(logging.INFO):
        await run.run_pipeline()

    assert "ML Engineer a" in pipeline.digest.read_text(encoding="utf-8")
    assert len(pipeline.emails) == 1
    assert "Pipeline complete - 1 of 2 jobs scored" in caplog.text


async def test_nothing_to_evaluate_is_not_a_failure(pipeline):
    """A day whose listings are all filtered out completes normally and stays seen."""
    pipeline.evaluated = []

    await run.run_pipeline()

    assert pipeline.digest.exists()
    assert _unseen_ids(pipeline.db_path, pipeline.listings) == []


async def test_failed_listing_is_retried_until_the_limit(pipeline):
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]
    await run.run_pipeline()
    assert pipeline.pool == ["a", "b"]

    # Something else scores each day, so these are partial failures too.
    for day in ("c", "d"):
        pipeline.listings.append(_listing(day))
        pipeline.evaluated = [_scored(_listing(day)), _unscored(_listing("b"))]
        await run.run_pipeline()
        assert pipeline.pool == ["b", day]

    pipeline.evaluated = []
    await run.run_pipeline()
    assert pipeline.pool == []


async def test_listing_scored_on_retry_is_not_evaluated_again(pipeline):
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]
    await run.run_pipeline()

    pipeline.evaluated = [_scored(_listing("b"))]
    await run.run_pipeline()
    assert pipeline.pool == ["b"]

    pipeline.evaluated = []
    await run.run_pipeline()
    assert pipeline.pool == []


async def test_listing_below_the_rank_cut_stays_seen(pipeline):
    """"b" was ingested but never came back from evaluation, so it did not fail."""
    pipeline.evaluated = [_scored(_listing("a"))]
    await run.run_pipeline()

    pipeline.evaluated = []
    await run.run_pipeline()
    assert pipeline.pool == []


async def test_total_failure_keeps_the_count_of_a_listing_being_retried(pipeline):
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]
    await run.run_pipeline()

    pipeline.listings.append(_listing("c"))
    pipeline.evaluated = [_unscored(_listing("b")), _unscored(_listing("c"))]
    with pytest.raises(JobScoutEvaluationError):
        await run.run_pipeline()

    with JobDatabase(pipeline.db_path) as db:
        rows = dict(db._conn.execute("SELECT id, evaluation_failures FROM seen_jobs"))
    assert rows == {"a": 0, "b": 1}


async def test_partial_failure_in_a_dry_run_does_not_touch_the_database(pipeline):
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]

    await run.run_pipeline(dry_run=True)

    assert not pipeline.db_path.exists()


async def test_email_names_the_unscored_listing(pipeline):
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]

    await run.run_pipeline()

    assert "ML Engineer b" in pipeline.emails[0]


async def test_unscored_listing_alone_does_not_trigger_an_email(pipeline, monkeypatch):
    monkeypatch.setattr(run.get_config().profile, "email_min_score", 9)
    pipeline.evaluated = [_scored(_listing("a")), _unscored(_listing("b"))]

    await run.run_pipeline()

    assert pipeline.emails == []
