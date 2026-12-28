"""Tests for storage/db.py.

All tests use SQLite :memory: — no files created or cleaned up.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from jobscout.models import FeedbackEntry, JobListing
from jobscout.storage.db import JobDatabase


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db() -> JobDatabase:
    return JobDatabase(Path(":memory:"))


def _make_job(id: str = "job-1", source: str = "adzuna_de", **overrides) -> JobListing:
    defaults = dict(
        id=id,
        source=source,
        title="ML Engineer",
        company="Acme GmbH",
        description="Machine learning role.",
        location="Berlin, Germany",
        remote_percentage=50,
        url="https://example.com/job/1",
        posted_date=datetime(2026, 3, 18, 9, 30, 0),
        fetched_at=datetime(2026, 3, 18, 12, 0, 0),
        raw_data={},
    )
    defaults.update(overrides)
    return JobListing(**defaults)


# ---------------------------------------------------------------------------
# Context manager
# ---------------------------------------------------------------------------

class TestContextManager:
    def test_opens_and_closes_cleanly(self, db):
        with db as d:
            assert d._conn is not None
        assert db._conn is None

    def test_requires_context_manager(self, db):
        with pytest.raises(RuntimeError, match="context manager"):
            db.filter_unseen([_make_job()])

    def test_creates_table_on_open(self, db):
        with db as d:
            rows = d._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='seen_jobs'"
            ).fetchall()
            assert len(rows) == 1

    def test_idempotent_table_creation(self, db):
        with db:
            pass
        with db as d:
            rows = d._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='seen_jobs'"
            ).fetchall()
            assert len(rows) == 1


# ---------------------------------------------------------------------------
# forget_seen
# ---------------------------------------------------------------------------

class TestForgetSeen:
    def test_empty_input_is_a_no_op(self, db):
        with db as d:
            d.mark_seen_bulk([_make_job()])
            d.forget_seen([])
            assert d.filter_unseen([_make_job()]) == []

    def test_forgets_only_the_jobs_passed(self, db):
        """Same id under another source stays: the key is (id, source)."""
        target = _make_job(id="1", source="freelancermap", company="Acme GmbH")
        same_id = _make_job(id="1", source="other", company="Beta Corp")
        other = _make_job(id="2", source="freelancermap", company="Gamma AG")
        with db as d:
            d.mark_seen_bulk([target, same_id, other])
            d.forget_seen([target])
            assert d.filter_unseen([target, same_id, other]) == [target]


# ---------------------------------------------------------------------------
# record_evaluation_results
# ---------------------------------------------------------------------------

class TestRecordEvaluationResults:
    def test_failed_job_is_retried_when_its_duplicate_was_also_recorded(self, db):
        """The dropped duplicate's row shares the fingerprint and must not block it."""
        winner = _make_job(id="1")
        duplicate = _make_job(id="2")
        with db as d:
            d.mark_seen_bulk([winner, duplicate])
            d.record_evaluation_results([], [winner], max_attempts=3)
            assert d.filter_unseen([winner], max_attempts=3) == [winner]

    def test_repost_that_misses_evaluation_does_not_end_the_retry(self, db):
        """A repost is recorded during the retry run, then falls below the rank cut."""
        failed = _make_job(id="1")
        repost = _make_job(id="2")
        with db as d:
            d.mark_seen_bulk([failed])
            d.record_evaluation_results([], [failed], max_attempts=2)
            d.mark_seen_bulk(d.filter_unseen([failed, repost], max_attempts=2))
            assert d.filter_unseen([failed, repost], max_attempts=2) == [failed, repost]

            d.record_evaluation_results([], [repost], max_attempts=2)
            assert d.filter_unseen([failed, repost], max_attempts=2) == []

    def test_retry_ends_at_the_limit_even_if_the_title_was_edited(self, db):
        job = _make_job(id="1")
        edited = _make_job(id="1", title="Senior ML Engineer")
        with db as d:
            d.mark_seen_bulk([job])
            d.record_evaluation_results([], [job], max_attempts=2)
            assert d.filter_unseen([edited], max_attempts=2) == [edited]
            d.record_evaluation_results([], [edited], max_attempts=2)
            assert d.filter_unseen([edited], max_attempts=2) == []

    def test_giving_up_is_logged_once_the_limit_is_reached(self, db, caplog):
        job = _make_job(id="1")
        with db as d:
            d.mark_seen_bulk([job])
            d.record_evaluation_results([], [job], max_attempts=2)
            assert "Giving up" not in caplog.text
            d.record_evaluation_results([], [job], max_attempts=2)
        assert "Giving up on job 1" in caplog.text

    def test_retry_keeps_the_stored_text_for_the_feedback_centroid(self, db):
        job = _make_job(id="1")
        with db as d:
            d.mark_seen_bulk([job])
            d.upsert_feedback([FeedbackEntry(id="1", source=job.source, status="interested")])
            d.record_evaluation_results([], [job], max_attempts=3)
            assert d.get_interested_descriptions() == ["ML Engineer. Machine learning role."]

    def test_database_from_before_the_column_keeps_its_rows_seen(self, tmp_path):
        db_path = tmp_path / "old.db"
        job = _make_job(id="1")
        with JobDatabase(db_path) as d:
            d.mark_seen_bulk([job])
            d._conn.execute("ALTER TABLE seen_jobs DROP COLUMN evaluation_failures")
            d._conn.commit()
        with JobDatabase(db_path) as d:
            assert d.filter_unseen([job], max_attempts=3) == []


# ---------------------------------------------------------------------------
# filter_unseen
# ---------------------------------------------------------------------------

class TestFilterUnseen:
    def test_empty_input_returns_empty(self, db):
        with db as d:
            assert d.filter_unseen([]) == []

    def test_all_unseen_on_empty_db(self, db):
        jobs = [_make_job(id=str(i)) for i in range(3)]
        with db as d:
            result = d.filter_unseen(jobs)
        assert result == jobs

    def test_seen_job_is_filtered_out(self, db):
        job = _make_job(id="seen-1")
        with db as d:
            d.mark_seen_bulk([job])
            result = d.filter_unseen([job])
        assert result == []

    def test_only_unseen_jobs_returned(self, db):
        seen = _make_job(id="seen-1", title="ML Engineer", company="Acme GmbH")
        unseen = _make_job(id="new-1", title="Data Engineer", company="Acme GmbH")
        with db as d:
            d.mark_seen_bulk([seen])
            result = d.filter_unseen([seen, unseen])
        assert result == [unseen]

    def test_same_id_different_source_both_unseen(self, db):
        # (id, source) is a composite key — same ID from different sources are independent.
        # Use distinct companies so fingerprints don't collide across sources.
        job_a = _make_job(id="job-1", source="adzuna_de", company="Acme GmbH")
        job_b = _make_job(id="job-1", source="jsearch", company="Beta Corp")
        with db as d:
            d.mark_seen_bulk([job_a])
            result = d.filter_unseen([job_a, job_b])
        assert result == [job_b]

    def test_batch_query_with_many_jobs(self, db):
        jobs = [_make_job(id=str(i), title=f"Engineer {i}") for i in range(50)]
        with db as d:
            d.mark_seen_bulk(jobs[:25])
            result = d.filter_unseen(jobs)
        assert len(result) == 25
        assert all(j.id in {str(i) for i in range(25, 50)} for j in result)

    def test_fingerprint_blocks_same_job_with_new_id(self, db):
        # Simulates JSearch returning a different ID for the same title+company.
        original = _make_job(id="id-original", title="ML Engineer", company="Acme GmbH")
        reentry = _make_job(id="id-new", title="ML Engineer", company="Acme GmbH")
        with db as d:
            d.mark_seen_bulk([original])
            result = d.filter_unseen([reentry])
        assert result == []

    def test_fingerprint_does_not_block_different_job_same_source(self, db):
        seen = _make_job(id="id-1", title="ML Engineer", company="Acme GmbH")
        different = _make_job(id="id-2", title="Data Engineer", company="Acme GmbH")
        with db as d:
            d.mark_seen_bulk([seen])
            result = d.filter_unseen([different])
        assert result == [different]

    def test_fingerprint_stored_on_insert(self, db):
        # "ML" expands to "machine learning" via _ABBREV normalization.
        job = _make_job(id="job-1", title="ML Engineer", company="Acme GmbH")
        with db as d:
            d.mark_seen_bulk([job])
            row = d._conn.execute(
                "SELECT fingerprint FROM seen_jobs WHERE id='job-1'"
            ).fetchone()
        assert row is not None
        assert row[0] == "machine learning engineer|acme gmbh"

    def test_backfill_sets_fingerprint_for_legacy_rows(self, tmp_path):
        # :memory: DBs don't persist across with-blocks, so use a real file.
        db_path = tmp_path / "test.db"
        with JobDatabase(db_path) as d:
            d._conn.execute(
                "INSERT OR IGNORE INTO seen_jobs (id, source, first_seen, title, company)"
                " VALUES (?, ?, ?, ?, ?)",
                ("legacy-1", "adzuna_de", "2026-01-01T00:00:00+00:00", "ML Engineer", "Acme GmbH"),
            )
            d._conn.commit()
        # Re-open — backfill runs on __enter__.
        with JobDatabase(db_path) as d:
            row = d._conn.execute(
                "SELECT fingerprint FROM seen_jobs WHERE id='legacy-1'"
            ).fetchone()
        assert row[0] == "machine learning engineer|acme gmbh"


# ---------------------------------------------------------------------------
# mark_seen_bulk
# ---------------------------------------------------------------------------

class TestMarkSeenBulk:
    def test_empty_input_is_noop(self, db):
        with db as d:
            d.mark_seen_bulk([])  # should not raise

    def test_marks_jobs_as_seen(self, db):
        jobs = [_make_job(id=str(i)) for i in range(5)]
        with db as d:
            d.mark_seen_bulk(jobs)
            result = d.filter_unseen(jobs)
        assert result == []

    def test_idempotent_double_insert(self, db):
        job = _make_job()
        with db as d:
            d.mark_seen_bulk([job])
            d.mark_seen_bulk([job])  # should not raise
            rows = d._conn.execute("SELECT COUNT(*) FROM seen_jobs").fetchone()[0]
        assert rows == 1

    def test_first_seen_timestamp_is_recorded(self, db):
        job = _make_job()
        with db as d:
            d.mark_seen_bulk([job])
            row = d._conn.execute("SELECT first_seen FROM seen_jobs").fetchone()
        assert row is not None
        assert row[0]  # non-empty ISO timestamp


# ---------------------------------------------------------------------------
# upsert_feedback
# ---------------------------------------------------------------------------

class TestUpsertFeedback:
    def _entry(self, id: str = "job-1", source: str = "adzuna_de", status: str = "applied") -> FeedbackEntry:
        return FeedbackEntry(id=id, source=source, status=status)

    def test_empty_input_is_noop(self, db):
        with db as d:
            d.upsert_feedback([])  # should not raise

    def test_inserts_entry(self, db):
        with db as d:
            d.upsert_feedback([self._entry()])
            row = d._conn.execute("SELECT id, source, status FROM feedback").fetchone()
        assert row == ("job-1", "adzuna_de", "applied")

    def test_updates_existing_status(self, db):
        with db as d:
            d.upsert_feedback([self._entry(status="interested")])
            d.upsert_feedback([self._entry(status="applied")])
            rows = d._conn.execute("SELECT status FROM feedback WHERE id='job-1'").fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "applied"

    def test_multiple_entries(self, db):
        entries = [self._entry(id=str(i), status="rejected") for i in range(5)]
        with db as d:
            d.upsert_feedback(entries)
            count = d._conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
        assert count == 5

    def test_creates_feedback_table_on_open(self, db):
        with db as d:
            rows = d._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='feedback'"
            ).fetchall()
        assert len(rows) == 1


# ---------------------------------------------------------------------------
# filter_feedback
# ---------------------------------------------------------------------------

class TestFilterFeedback:
    def test_empty_input_returns_empty(self, db):
        with db as d:
            assert d.filter_feedback([]) == []

    def test_no_feedback_returns_all(self, db):
        jobs = [_make_job(id=str(i)) for i in range(3)]
        with db as d:
            result = d.filter_feedback(jobs)
        assert result == jobs

    def test_applied_job_is_excluded(self, db):
        job = _make_job(id="job-1")
        with db as d:
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="applied")])
            result = d.filter_feedback([job])
        assert result == []

    def test_rejected_job_is_excluded(self, db):
        job = _make_job(id="job-1")
        with db as d:
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="rejected")])
            result = d.filter_feedback([job])
        assert result == []

    def test_interested_job_is_kept(self, db):
        job = _make_job(id="job-1")
        with db as d:
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="interested")])
            result = d.filter_feedback([job])
        assert result == [job]

    def test_only_excluded_jobs_removed(self, db):
        applied = _make_job(id="job-1")
        kept = _make_job(id="job-2")
        with db as d:
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="applied")])
            result = d.filter_feedback([applied, kept])
        assert result == [kept]

    def test_source_scoped_exclusion(self, db):
        # Same id, different source — only the matching source is excluded
        adzuna_job = _make_job(id="job-1", source="adzuna_de")
        jsearch_job = _make_job(id="job-1", source="jsearch")
        with db as d:
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="applied")])
            result = d.filter_feedback([adzuna_job, jsearch_job])
        assert result == [jsearch_job]


# ---------------------------------------------------------------------------
# mark_seen_bulk — text storage
# ---------------------------------------------------------------------------

class TestMarkSeenBulkText:
    def test_stores_title_and_description(self, db):
        job = _make_job(id="job-1", title="ML Engineer", description="Machine learning role.")
        with db as d:
            d.mark_seen_bulk([job])
            row = d._conn.execute("SELECT title, description FROM seen_jobs WHERE id='job-1'").fetchone()
        assert row == ("ML Engineer", "Machine learning role.")

    def test_idempotent_does_not_overwrite(self, db):
        job = _make_job(id="job-1", title="ML Engineer", description="Machine learning role.")
        with db as d:
            d.mark_seen_bulk([job])
            d.mark_seen_bulk([job])
            count = d._conn.execute("SELECT COUNT(*) FROM seen_jobs WHERE id='job-1'").fetchone()[0]
        assert count == 1


# ---------------------------------------------------------------------------
# get_interested_descriptions
# ---------------------------------------------------------------------------

class TestGetInterestedDescriptions:
    def test_returns_empty_when_no_feedback(self, db):
        job = _make_job(id="job-1")
        with db as d:
            d.mark_seen_bulk([job])
            result = d.get_interested_descriptions()
        assert result == []

    def test_returns_text_for_interested_and_applied(self, db):
        interested = _make_job(id="job-1", title="ML Engineer", description="ML role.")
        applied = _make_job(id="job-2", title="SWE", description="Backend role.")
        rejected = _make_job(id="job-3", title="PM", description="Product role.")
        with db as d:
            d.mark_seen_bulk([interested, applied, rejected])
            d.upsert_feedback([
                FeedbackEntry(id="job-1", source="adzuna_de", status="interested"),
                FeedbackEntry(id="job-2", source="adzuna_de", status="applied"),
                FeedbackEntry(id="job-3", source="adzuna_de", status="rejected"),
            ])
            result = d.get_interested_descriptions()
        assert set(result) == {"ML Engineer. ML role.", "SWE. Backend role."}

    def test_returns_empty_when_interested_job_has_no_text(self, db):
        # Simulate a legacy row with NULL description (e.g. pre-schema-update)
        with db as d:
            d._conn.execute(
                "INSERT OR IGNORE INTO seen_jobs (id, source, first_seen) VALUES (?, ?, ?)",
                ("job-x", "adzuna_de", "2026-01-01T00:00:00+00:00"),
            )
            d._conn.commit()
            d.upsert_feedback([FeedbackEntry(id="job-x", source="adzuna_de", status="interested")])
            result = d.get_interested_descriptions()
        assert result == []


# ---------------------------------------------------------------------------
# get_unreviewed_for_date
# ---------------------------------------------------------------------------

class TestGetUnreviewedForDate:
    TARGET_DATE = date(2026, 3, 25)
    OTHER_DATE = date(2026, 3, 24)

    def _insert_job(self, d, job_id: str, dt: date, source: str = "adzuna_de") -> None:
        d._conn.execute(
            "INSERT OR IGNORE INTO seen_jobs (id, source, first_seen, title, company)"
            " VALUES (?, ?, ?, ?, ?)",
            (job_id, source, f"{dt.isoformat()}T10:00:00+00:00", f"Role {job_id}", f"Company {job_id}"),
        )
        d._conn.commit()

    def test_returns_unlabeled_jobs_for_date(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            self._insert_job(d, "job-2", self.TARGET_DATE)
            result = d.get_unreviewed_for_date(self.TARGET_DATE)
        assert len(result) == 2
        ids = {r[0] for r in result}
        assert ids == {"job-1", "job-2"}

    def test_excludes_jobs_with_any_feedback_status(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            self._insert_job(d, "job-2", self.TARGET_DATE)
            self._insert_job(d, "job-3", self.TARGET_DATE)
            self._insert_job(d, "job-4", self.TARGET_DATE)
            d.upsert_feedback([
                FeedbackEntry(id="job-1", source="adzuna_de", status="applied"),
                FeedbackEntry(id="job-2", source="adzuna_de", status="rejected"),
                FeedbackEntry(id="job-3", source="adzuna_de", status="skipped"),
            ])
            result = d.get_unreviewed_for_date(self.TARGET_DATE)
        assert len(result) == 1
        assert result[0][0] == "job-4"

    def test_returns_empty_for_different_date(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.OTHER_DATE)
            result = d.get_unreviewed_for_date(self.TARGET_DATE)
        assert result == []

    def test_returns_empty_when_all_have_feedback(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="interested")])
            result = d.get_unreviewed_for_date(self.TARGET_DATE)
        assert result == []

    def test_result_includes_title_and_company(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            result = d.get_unreviewed_for_date(self.TARGET_DATE)
        job_id, source, title, company = result[0]
        assert job_id == "job-1"
        assert source == "adzuna_de"
        assert title == "Role job-1"
        assert company == "Company job-1"


# ---------------------------------------------------------------------------
# mark_in_digest / get_unreviewed_for_digest
# ---------------------------------------------------------------------------

class TestDigestTracking:
    TARGET_DATE = date(2026, 3, 26)
    OTHER_DATE = date(2026, 3, 25)

    def _insert_job(self, d, job_id: str, dt: date, source: str = "adzuna_de") -> None:
        d._conn.execute(
            "INSERT OR IGNORE INTO seen_jobs (id, source, first_seen, title, company)"
            " VALUES (?, ?, ?, ?, ?)",
            (job_id, source, f"{dt.isoformat()}T10:00:00+00:00", f"Role {job_id}", f"Company {job_id}"),
        )
        d._conn.commit()

    def test_mark_in_digest_inserts_rows(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            self._insert_job(d, "job-2", self.TARGET_DATE)
            d.mark_in_digest([("job-1", "adzuna_de"), ("job-2", "adzuna_de")], self.TARGET_DATE)
            count = d._conn.execute("SELECT COUNT(*) FROM digest_jobs").fetchone()[0]
        assert count == 2

    def test_mark_in_digest_is_idempotent(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            d.mark_in_digest([("job-1", "adzuna_de")], self.TARGET_DATE)
            d.mark_in_digest([("job-1", "adzuna_de")], self.TARGET_DATE)
            count = d._conn.execute("SELECT COUNT(*) FROM digest_jobs").fetchone()[0]
        assert count == 1

    def test_mark_in_digest_empty_is_noop(self, db):
        with db as d:
            d.mark_in_digest([], self.TARGET_DATE)
            count = d._conn.execute("SELECT COUNT(*) FROM digest_jobs").fetchone()[0]
        assert count == 0

    def test_get_unreviewed_for_digest_returns_digest_jobs(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            self._insert_job(d, "job-2", self.TARGET_DATE)  # seen but not in digest
            d.mark_in_digest([("job-1", "adzuna_de")], self.TARGET_DATE)
            result = d.get_unreviewed_for_digest(self.TARGET_DATE)
        assert len(result) == 1
        assert result[0][0] == "job-1"

    def test_get_unreviewed_for_digest_excludes_reviewed(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            self._insert_job(d, "job-2", self.TARGET_DATE)
            d.mark_in_digest([("job-1", "adzuna_de"), ("job-2", "adzuna_de")], self.TARGET_DATE)
            d.upsert_feedback([FeedbackEntry(id="job-1", source="adzuna_de", status="applied")])
            result = d.get_unreviewed_for_digest(self.TARGET_DATE)
        assert len(result) == 1
        assert result[0][0] == "job-2"

    def test_get_unreviewed_for_digest_returns_empty_for_untracked_date(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.OTHER_DATE)
            result = d.get_unreviewed_for_digest(self.TARGET_DATE)
        assert result == []

    def test_get_unreviewed_for_digest_includes_title_and_company(self, db):
        with db as d:
            self._insert_job(d, "job-1", self.TARGET_DATE)
            d.mark_in_digest([("job-1", "adzuna_de")], self.TARGET_DATE)
            result = d.get_unreviewed_for_digest(self.TARGET_DATE)
        job_id, source, title, company = result[0]
        assert job_id == "job-1"
        assert source == "adzuna_de"
        assert title == "Role job-1"
        assert company == "Company job-1"
