# Build Log

Chronological record of what was built each session.

## Day 1 — 2026-03-17

**Goal:** Project setup, data model, first adapter.

**Files created**
- `pyproject.toml` — package metadata, dependencies, pytest config (`asyncio_mode=auto`)
- `profile.yaml` — full search profile (Germany, ML/AI roles, €50K salary floor)
- `src/jobscout/models.py` — `JobListing` (frozen dataclass), `EvaluationResult` (Pydantic, score 1–10), `ScoredJob`, `UserProfile` and sub-models
- `src/jobscout/config.py` — `AppConfig` (Pydantic), lazy singleton `get_config()`, `reset_config()` for tests
- `src/jobscout/adapters/base.py` — `JobAdapter` ABC, `JobScoutAdapterError`
- `src/jobscout/adapters/adzuna.py` — `AdzunaAdapter` with Pydantic validation, pagination, `_infer_remote_policy()`, `_infer_seniority()`, `_parse_date()`
- `tests/fixtures/sample_adzuna_response.json` — 3-listing fixture
- `tests/test_adapters.py` — 28 passing tests

**Key decisions**
- `JobListing` is a frozen dataclass (immutable, hashable); Pydantic only for external data
- `Literal` types for `RemotePolicy`/`Seniority` (not Enum — serializes as plain string)
- Config uses lazy singleton to avoid breaking tests at import time
- Adzuna adapter does not apply salary/city filters at API level — German listings rarely disclose salary; city filtering would drop remote roles

---

## Day 2 — 2026-03-18

**Goal:** Hard filter, SQLite cache, pipeline orchestrator.

**Files created**
- `src/jobscout/filters/hard_filter.py` — `apply_hard_filter()` with 6 predicates: seniority → company → exclude keywords → require keywords (word-boundary regex) → salary → location
- `src/jobscout/storage/db.py` — `JobDatabase` context manager; `filter_unseen()` via batch SQL; `mark_seen_bulk()` with `INSERT OR IGNORE`
- `src/jobscout/run.py` — pipeline orchestrator; config-driven adapter registry; `--dry-run`, `--verbose`, `--max-results` CLI flags
- `tests/test_filter.py` — 36 passing tests
- `tests/test_db.py` — 14 passing tests (all use `:memory:` SQLite)

**Key decisions**
- Predicate order: seniority → company → exclude → require → salary → location (cheapest/most-aggressive first)
- `not_specified` seniority and `None` salary → benefit of the doubt (always pass)
- `require_any_keyword` uses `\b` word-boundary regex to prevent "ML" matching "XML"/"email"
- `filter_unseen` uses a single batch SQL query, not N individual lookups
- Dry-run skips all DB writes including `mark_seen_bulk`

---

## Day 3 (session 1) — 2026-03-19

**Goal:** Smoke test existing pipeline; fix bugs found during first real run.

**Bugs fixed**
- **SSL cert missing**: Conda sets `SSL_CERT_FILE=$CONDA_PREFIX/ssl/cacert.pem` on activation, but `ssl/` dir wasn't created. Fixed by copying from `Library/ssl/cacert.pem`.
- **Adzuna query returns 0 results**: `what = " ".join(target_roles)` sends a long phrase as an AND match → no results. Fixed by switching to `what_or` with ML-specific keywords (`"machine learning MLOps NLP AI engineer data scientist"`).
- **Location filter drops all jobs**: `target_countries = ["Germany"]` checked against Adzuna location strings like `"Berlin"` or `"Frankfurt am Main, Hessen"` — never matches. Fixed in two places:
  - `adzuna.py` `_normalize()`: appends `, Germany` to city-only location strings (all `/de/` results are Germany jobs)
  - `profile.yaml`: added `"Deutschland"` to `target_countries` for locations Adzuna returns in German

**Pipeline smoke test result**
```
50 jobs fetched → 32 passed hard filter (36% filtered)
```
End-to-end flow confirmed working through the hard filter stage.

**Next: Day 3 proper**
- `ranking/embedder.py` + `ranking/scorer.py` + `tests/test_ranking.py`

---

## Day 3 (session 2) — 2026-03-19

**Goal:** Embed + Rank stage.

**Files created**
- `src/jobscout/ranking/embedder.py` — `ProfileEmbedder` class; eager model load; profile text from `target_roles` + `skills.strong` + `skills.working_knowledge`; profile embedding cached (invalidates on text change); jobs encoded in a single batched call; `normalize_embeddings=True` hardcoded
- `src/jobscout/ranking/scorer.py` — `rank_jobs(jobs, profile, embedder)` function; cosine similarity via dot product on L2-normalised vectors; returns `list[ScoredJob]` sorted descending; returns early on empty input
- `tests/test_ranking.py` — 5 tests; module-scoped embedder fixture (loads once); ML job vs Software Engineer job; asserts ranking, sort order, score range, edge cases

**Files modified**
- `src/jobscout/run.py` — return type `list[JobListing]` → `list[ScoredJob]`; embedder constructed once; filter+rank unified into single code path after if/else dedup block; `JobListing` import restored
- `CLAUDE.md` — model updated from `all-MiniLM-L6-v2` to `multi-qa-MiniLM-L6-cos-v1`

**Key decisions**
- `multi-qa-MiniLM-L6-cos-v1` over `all-MiniLM-L6-v2`: same speed/size, trained for asymmetric semantic search (short query vs long document), 512-token limit vs 256
- Profile text: `target_roles` + `skills.strong` + `skills.working_knowledge` only — no location/salary/seniority (hard filter handles those; pollutes semantic signal)
- Job text: `"{title}. {description}"` only — company excluded (noise), no structural fields
- `rank_jobs` returns all ranked results — top-N cutoff is the LLM evaluator's responsibility
- `ProfileEmbedder` model_name is a constructor parameter (default = `multi-qa-MiniLM-L6-cos-v1`) — flexible for test injection

**Post-review fixes (simplify pass)**
- `ProfileEmbedder()` was being instantiated twice in `run.py` (once per branch) — unified to single construction before the if/else block
- Missing `JobListing` import in `run.py` — restored
- Duplicate filter+rank lines across dry-run and non-dry-run paths — deduplicated into single code path
- `test_empty_input_returns_empty` was creating a new `ProfileEmbedder()` — switched to module-scoped fixture

**Test count:** 83 passing

---

## Day 4 — 2026-03-20

**Goal:** LLM Evaluate stage.

**Files created**
- `src/jobscout/evaluation/prompt.py` — `SYSTEM_PROMPT` constant + `build_prompt(job, profile) -> str`; profile sections (roles, strong skills, working knowledge) + job fields (title, company, location, description)
- `src/jobscout/evaluation/evaluator.py` — `evaluate_jobs()`: sequential calls, top-25 slice, graceful per-job failure (`llm_score=None`), `final_score = 0.4 * embedding + 0.6 * (match_score / 10)`; private `_evaluate_one()` handles API call + JSON parse + Pydantic validation
- `tests/test_evaluation.py` — 9 tests: success path, API failure, bad JSON, top_n slicing, empty input, partial failure, prompt content

**Files modified**
- `src/jobscout/config.py` — added `llm_model: str = "claude-haiku-4-5-20251001"` (single field to swap models pipeline-wide)
- `src/jobscout/run.py` — wired `evaluate_jobs` after `rank_jobs`; `anthropic.AsyncAnthropic` client constructed once in pipeline

**Key decisions**
- Sequential Haiku calls — predictable rate limit behaviour; parallel rejected
- On evaluation failure: retain job with `llm_score=None`, never drop
- Return top 25 only — delivery stage only sees evaluated jobs
- `model` is a parameter, not hardcoded — `config.llm_model` is the single change point

**Post-review fixes (simplify pass)**
- `_SYSTEM` / `SYSTEM_PROMPT = _SYSTEM` alias removed — constant named `SYSTEM_PROMPT` directly
- `max_tokens` reduced 512 → 256 (typical response ~100–150 tokens; 256 gives adequate buffer with lower p99 latency)

**Test count:** 92 passing

---

## Day 5 — 2026-03-20

**Goal:** Deliver stage + end-to-end smoke test.

**Files created**
- `src/jobscout/delivery/formatter.py` — `format_digest(jobs, run_date)`: filters to evaluated jobs only, renders rank/title/company/location/salary/score/skills/gaps/explanation/URL as markdown; `_format_job()` + `_format_salary()` helpers
- `src/jobscout/delivery/writer.py` — `write_digest(content, digests_dir, run_date)`: writes `digests/YYYY-MM-DD.md`; creates dir if needed; silent overwrite on same-day re-run
- `src/jobscout/delivery/email_sender.py` — `send_digest(content, config, run_date)`: markdown → HTML via `markdown` lib; SMTP with STARTTLS; skips silently if credentials missing; `_is_configured()` guard

**Files modified**
- `src/jobscout/config.py` — replaced Telegram fields with SMTP credentials (`smtp_host`, `smtp_port`, `smtp_user`, `smtp_password`, `email_to`, `email_from`); all optional, all from env vars; switched `anthropic_api_key` → `openai_api_key`; `llm_model` default → `gpt-4o-mini`
- `src/jobscout/evaluation/evaluator.py` — swapped `anthropic.AsyncAnthropic` → `openai.AsyncOpenAI`; `messages.create` → `chat.completions.create`; `content[0].text` → `choices[0].message.content`
- `src/jobscout/run.py` — wired `format_digest → write_digest → send_digest` after evaluation; `run_date = date.today()` captured once and passed to all three to prevent midnight race condition
- `tests/test_evaluation.py` — all mocks updated to OpenAI response shape (`chat.completions.create`, `choices[0].message.content`)
- `pyproject.toml` — replaced `python-telegram-bot` with `markdown>=3.7` and `openai>=1.0`

**Key decisions**
- Email over Telegram — user preference; HTML body via `markdown` lib, plain text fallback attached (RFC 2046 multipart/alternative)
- `gpt-4o-mini` over Claude Haiku — Anthropic credits exhausted; gpt-4o-mini is the direct equivalent (fast, cheap, strong JSON output)
- `run_date` captured once in `run.py` and threaded to all three delivery functions — eliminates midnight date mismatch between filename, header, and email subject
- `server.ehlo()` removed — `starttls()` calls it internally; explicit call was a redundant round-trip

**Post-review fixes (simplify pass)**
- Redundant `server.ehlo()` removed from `email_sender.py`
- `header +=` mutation in `format_digest` replaced with two distinct variables (`title`, `count`)
- `run_date` passed explicitly to all delivery functions (race condition fix)

**Smoke test result (dry-run, 2026-03-20)**
```
100 fetched → 74 hard filter → 25 evaluated (gpt-4o-mini) → digest written
Score range: 5–9/10 | Best match: Kiwigrid ML Engineer (9/10)
```

**Test count:** 92 passing

---

## Day 6 — 2026-03-21

**Goal:** Delivery tests, first real pipeline run, deduplication verification, evaluation prompt tuning.

**Files created**
- `tests/test_delivery.py` — 29 tests covering `formatter.py`, `writer.py`, `email_sender.py`; `_mock_smtp()` context manager helper; `tmp_path` for file I/O; no network calls

**Files modified**
- `src/jobscout/evaluation/prompt.py` — tightened `matching_skills` instruction: prefer distinctive skills over generic ones (e.g. RAG systems over Python/Docker), prefer strong-list skills when both tiers match, only include skills the job specifically calls for

**Key decisions**
- `_mock_smtp(enter_side_effect=None)` context manager extracts the repeated 4-line SMTP patch setup shared across `TestSendDigest` tests
- `_make_scored_job` in `test_delivery.py` takes `salary_min`/`salary_max` kwargs — avoids manual `JobListing` reconstruction for the no-salary test case
- Prompt tuning: rewrote the `matching_skills` field description only; no changes to `build_prompt()`, profile format, or evaluator — the two-tier profile (`Strong skills` / `Working knowledge`) already gives the LLM the signal it needs
- Validated prompt change with a live 5-job eval: Merantix Momentum NLP went from `[Python, PyTorch, TensorFlow]` → `[RAG systems, LangChain, Vector DBs, LLM dev, Prompt eng]`

**First real pipeline run (2026-03-21)**
```
100 fetched → 25 passed hard filter → 25 evaluated (gpt-4o-mini) → digest written
Score range: 3–10/10 | Best match: Freenow ML Engineer (10/10), Dropbox ML Engineer (9/10)
Deduplication: second run returned 0 new jobs — idempotency confirmed
```

**Test count:** 129 passing

---

## Day 7 — 2026-03-21

**Goal:** Resend email delivery, JSearch second source adapter, feedback loop to DB.

**Files created**
- `src/jobscout/adapters/jsearch.py` — JSearch adapter via OpenWebNinja API; single call with `num_pages`; no salary fields; `job_is_remote=True` overrides inference
- `src/jobscout/adapters/inference.py` — shared `_infer_remote_policy`, `_infer_seniority`, `_parse_date` extracted from both adapters
- `tests/fixtures/sample_jsearch_response.json` — 3-listing fixture for JSearch tests
- `docs/handoff_day7.md` — session handoff

**Files modified**
- `src/jobscout/delivery/email_sender.py` — replaced smtplib with Resend SDK; `send_digest` made `async`; `asyncio.to_thread()` wraps sync Resend call
- `src/jobscout/adapters/adzuna.py` — removed duplicate inference helpers; imports from `inference.py`
- `src/jobscout/storage/db.py` — added `feedback` table; `upsert_feedback`, `filter_feedback`, `_id_source_params` helper
- `src/jobscout/models.py` — removed `MarketsConfig`; added `FeedbackStatus` and `FeedbackEntry`
- `src/jobscout/config.py` — removed SMTP fields; added `resend_api_key`, `open_web_ninja_api_key`, `email_to`, `email_from`
- `src/jobscout/run.py` — parallel ingest via `asyncio.gather()`; feedback sync + filter; `--apply-feedback` flag; fixed missing `await send_digest`
- `profile.yaml` — removed `markets` block
- `.env.example` — added Resend and JSearch entries
- `pyproject.toml` — added `resend>=2.0`
- `tests/test_adapters.py` — added JSearch tests (20 new)
- `tests/test_db.py` — added feedback tests (12 new)
- `tests/test_delivery.py` — updated SMTP mocks to Resend SDK mocks

**Key decisions**
- Key-presence gates sources: `_ADAPTER_REGISTRY` runs all adapters; each self-disables without a key. Removed `markets.active` from `profile.yaml` — it conflated source selection with user preferences and wasn't a real market selector.
- Shared `inference.py`: three identical helpers extracted from both adapters to eliminate duplication and give keyword lists a single source of truth.
- Feedback design: `data/feedback.yaml` → DB `feedback` table → filter step between dedup and hard filter. `applied`/`rejected` suppress future appearances; `interested` passes through. No ranking influence yet.
- `FeedbackEntry` moved to `models.py` — all domain models belong there, not in entry points.

**Bug fixed**
- `send_digest` was called without `await` in `run.py` after being made `async` — email was silently skipped on every pipeline run.

**Test count:** 159 passing

---

## Day 8 — 2026-03-21

**Goal:** Feedback centroid ranking signal — use `interested` history to boost similar new jobs.

**Files modified**
- `src/jobscout/config.py` — added `feedback_weight: float = 0.2` to `AppConfig`; loaded from `FEEDBACK_WEIGHT` env var; `@field_validator` enforces range `[0, 1]`
- `src/jobscout/storage/db.py` — added nullable `title TEXT` and `description TEXT` columns to `seen_jobs`; `mark_seen_bulk` now stores job text; new `get_interested_descriptions()` method (JOIN on feedback table, returns `"{title}. {description}"` strings)
- `src/jobscout/ranking/embedder.py` — added `encode_texts(list[str])` method; `encode_jobs` refactored to delegate to it
- `src/jobscout/ranking/scorer.py` — `rank_jobs` accepts `feedback_docs: list[str] | None` and `feedback_weight: float`; computes centroid of feedback embeddings, normalises, and blends: `(1 - w) * profile_score + w * centroid_score`
- `src/jobscout/run.py` — loads `feedback_docs` from DB inside context block; passes to `rank_jobs` with `config.feedback_weight`; `send_digest` now skipped on `--dry-run`; email format fixed (`nl2br` extension + Score/Location/Remote on separate lines)
- `src/jobscout/delivery/formatter.py` — Score/Location/Remote split into separate lines (were string-concatenated into one)
- `src/jobscout/delivery/email_sender.py` — added `nl2br` to markdown extensions so single newlines render as `<br>` in HTML
- `tests/test_db.py` — 4 new tests: text storage in `mark_seen_bulk`, `get_interested_descriptions` join correctness, NULL guard
- `tests/test_ranking.py` — 2 new tests: no-op with empty feedback docs, centroid widens score gap

**Key decisions**
- `interested` only in centroid — `applied` may reflect necessity not preference
- `feedback_weight` lives in `AppConfig` (pipeline config, not user preference) — overridable via env var
- No threshold: 0.2 weight limits noise from sparse data; activates from first `interested` job
- Job text stored in `seen_jobs` (nullable columns) — no migration needed for fresh DB; backward compatible schema
- `--dry-run` now skips email delivery (previously sent real emails)
- `encode_jobs` delegates to `encode_texts` — single encode call site in embedder

**Bug fixed**
- `--dry-run` was sending real emails — guarded `send_digest` with `if not dry_run`

**Schema change**
- `seen_jobs` table has new nullable columns — delete `data/jobscout.db` and rebuild when upgrading

**Smoke test result (2026-03-21)**
```
156 jobs stored — 0 NULL titles/descriptions — feedback table empty (no feedback.yaml yet)
Email delivered with corrected per-line formatting
```

**Test count:** 166 passing

---

## Day 9 — 2026-03-24

**Goal:** JSearch null description fix, email score threshold, job ID in digest, `--since` flag, misc pipeline fixes.

**Files modified**
- `src/jobscout/adapters/base.py` — added `filter_by_since(listings, since)` shared helper; updated `fetch()` abstract signature to accept `since: date | None = None`
- `src/jobscout/adapters/jsearch.py` — `job_description: str | None = None` (was `str = ""`); added `job_highlights: dict | None = None`; `_highlights_to_text()` fallback when description is null; `_since_to_date_posted()` maps a date to JSearch's fixed `date_posted` buckets; post-filter via `filter_by_since()`; `_DatePostedBucket` Literal type
- `src/jobscout/adapters/adzuna.py` — `since` param; passes `max_days_old` to API to reduce pages fetched; post-filter via `filter_by_since()`
- `src/jobscout/models.py` — added `email_min_score: int = Field(default=7, ge=1, le=10)` to `UserProfile`
- `src/jobscout/delivery/formatter.py` — added `**ID:** {id} | **Source:** {source}` line to each job card
- `src/jobscout/run.py` — email now filtered to `evaluation.match_score >= email_min_score`; file digest still contains all evaluated jobs; email skipped entirely (with INFO log) when no jobs qualify; `--since YYYY-MM-DD` CLI flag; `since` threaded to all adapter `fetch()` calls
- `profile.yaml` — added `email_min_score: 7`
- `tests/fixtures/sample_jsearch_response.json` — added jsearch_004 (null description + highlights) and jsearch_005 (both null)
- `tests/test_adapters.py` — tests for null description, highlights fallback, `_since_to_date_posted` mapping, `filter_by_since` post-filter behaviour
- `tests/test_delivery.py` — test for ID/source in digest output

**Key decisions**
- JSearch null description: allow `None`, fall back to `job_highlights` dict (flattened to text), then `""` — keeps listing in pipeline rather than dropping it; 35/53 JSearch listings were being dropped before this fix
- Email threshold in `profile.yaml` (`email_min_score`): user-tunable preference; file digest always contains full archive; only email is filtered
- Email skip guard: `send_digest` not called when `email_jobs` is empty — avoids sending "No evaluated matches" emails
- `filter_by_since` extracted to `base.py`: identical post-filter logic was duplicated across both adapters; shared helper eliminates duplication and is tested directly
- `--since` uses the tightest available JSearch `date_posted` bucket; Adzuna gets `max_days_old` to reduce pages fetched; both apply an exact post-filter on `posted_date` regardless
- Jobs with `posted_date = None` always pass the `--since` filter (conservative — don't discard potentially good jobs)

**Bugs fixed**
- JSearch dropped 35/53 listings due to `job_description: null` failing Pydantic `str` validation
- Pipeline could send up to 3 emails per day if run multiple times (investigated; caused by running verbose + non-verbose runs in same session — no code bug, operational issue)

**Test count:** 185 passing

---

## Day 10 — 2026-03-24

**Goal:** Cross-source deduplication, false positive triage from digest review.

**Files created**
- `src/jobscout/filters/dedup.py` — `_fingerprint(title, company)` normaliser + `deduplicate_listings()`
- `tests/test_dedup.py` — 11 tests covering fingerprint normalisation, cross-source dedup, within-source dedup, longest-description selection, abbreviation expansion, punctuation stripping, location exclusion
- `docs/plan-cross-source-dedup.md` — design doc for dedup approach

**Files modified**
- `src/jobscout/run.py` — wired `deduplicate_listings` into pipeline after `mark_seen_bulk`; import added
- `profile.yaml` — added `"audio"` and `"QA"` to `dealbreakers.exclude_keywords` after triage of first real digests

**Key decisions**
- Fingerprint on `title + company` only — location excluded because remote jobs have inconsistent location data, and same role in two cities is likely one hire
- All unseen jobs marked seen *before* dedup — ensures neither variant of a duplicate resurfaces on the next run; best listing (longest description) is selected for the current run
- Abbreviation expansion (`sr→senior`, `ml→machine learning`, etc.) at fingerprint time prevents the same role with abbreviated vs full titles from being treated as distinct
- `"audio"` and `"QA"` added as hard excludes after reviewing real digest output and finding them as consistent false positives

**Test count:** 196 passing

---

## Day 11 — 2026-03-25

**Goal:** Fix dormant feedback centroid signal; add `--review` interactive labeling mode.

**Files created**
- *(none)*

**Files modified**
- `src/jobscout/models.py` — added `"skipped"` to `FeedbackStatus` Literal
- `src/jobscout/config.py` — added `feedback_path` property to `AppConfig` (eliminates 3 duplicated path expressions)
- `src/jobscout/storage/db.py` — extended `get_interested_descriptions()` to include `applied` status; added `company TEXT` column to `seen_jobs` with `ALTER TABLE` migration; added `first_seen` index; added `get_unreviewed_for_date(dt)` method; updated `mark_seen_bulk` to store `company`
- `src/jobscout/run.py` — implemented `_run_review(review_date)`; added `--review [YYYY-MM-DD]` CLI flag; replaced all inline `feedback_path` expressions with `config.feedback_path`; hoisted `status_map` outside loop
- `tests/test_db.py` — renamed `test_returns_text_for_interested_only` → `test_returns_text_for_interested_and_applied`; updated assertion to include `applied` entries; added `TestGetUnreviewedForDate` (5 tests)

**Key decisions**
- `applied` added to centroid signal — user's workflow is apply-or-reject (never `interested`), so `applied` is the only available positive signal; semantically stronger than `interested` anyway
- `skipped` tracked in DB only, not written to `feedback.yaml` — keeps yaml clean for human review; skip is an ephemeral cursor state, not meaningful feedback
- `--review` reads from `seen_jobs` (title + company), not the digest file — avoids fragile markdown parsing; user reads digest side-by-side
- DB connection held open during interactive loop — safe for single-user local SQLite; context manager guarantees cleanup
- `ALTER TABLE ADD COLUMN` migration re-raises on any `OperationalError` that isn't "duplicate column name" — avoids silently swallowing unrelated DB errors
- `feedback_path` moved to `AppConfig` property — was duplicated in 3 places in `run.py`

**Test count:** 201 passing

**Also this session — LLM scoring calibration**

Root cause: gpt-4o-mini was inflating scores (8–9 for mediocre fits) because the profile sent to the evaluator was too thin — just a skills list, no experience context, no ideal role description, no penalisation rules.

**Files modified (second pass)**
- `profile.yaml` — added `background`, `ideal_role`, `deprioritise` free-text fields; expanded `target_roles` (added `AI Application Engineer`, `GenAI Engineer`, `LLM Engineer`, `AI Software Engineer`); expanded `skills.strong` (NLP pipelines, agentic systems, OpenAI API); moved PyTorch/TensorFlow to `learning`; added `Kubernetes`, `Big Data`, `Recommendation Engine`, `Computer Vision` to `exclude_keywords`; expanded `require_any_keyword`; lowered `email_min_score` to 5
- `src/jobscout/models.py` — added `background: str`, `ideal_role: str`, `deprioritise: list[str]` optional fields to `UserProfile`
- `src/jobscout/evaluation/prompt.py` — full rewrite: explicit 3-step scoring process (base score → adjustments → cap); base score of 6 for reasonable overlap, 4 for weak overlap; degree penalty split into -2 (hard mandatory) vs -1 (comparable accepted); removed German language penalty (candidate targets Germany and speaks German); added -1 for MLOps/cloud as core, -1 for senior level, -1 for non-tech company without AI unit; boosts for LLM/RAG ownership (+1), specialist AI unit (+1), explicit LangChain/RAG/vector DB in stack (+1); `build_prompt()` now injects `background`, `ideal_role`, and `deprioritise` from profile; cap at 9

**Key decisions**
- `--review` surfaces all 18 `seen_jobs` entries but user only had context for 8 (the digest jobs) — known gap, fix deferred: will store evaluated job IDs at pipeline time so `--review` can filter to digest-only jobs
- German language penalty removed from prompt: candidate targets Germany and speaks German; penalising all German-requirement roles would incorrectly downrank valid fits like ML Reply
- Degree penalty split: "CS or comparable" is -1 not -2 — ML Reply uses this phrasing and should score ~8, which validated the calibration
- Stack boost (+1 for LangChain/RAG/vector DB explicitly named) added to create ceiling room — without it, most roles cap at 7 even with both other boosts
- Validated calibration by manually scoring ML Reply JD: expected ~8, confirmed the rules produce that result after fixes

---

## Day 12 — 2026-03-26

**Goal:** Fix `--review` to only surface jobs that appeared in the digest (scored >= `email_min_score`), not all `seen_jobs`.

**Files created**
- *(none)*

**Files modified**
- `src/jobscout/storage/db.py` — added `_CREATE_DIGEST_JOBS` DDL (`digest_jobs` table: `id, source, digest_date`, PK on all three); table created in `__enter__`; added `mark_in_digest(ids_sources, digest_date)` — bulk insert, idempotent; added `get_unreviewed_for_digest(dt)` — JOINs `seen_jobs` with `digest_jobs`, excludes rows with any feedback entry
- `src/jobscout/run.py` — `_run_review` now calls `get_unreviewed_for_digest` instead of `get_unreviewed_for_date`; empty result prints a clear message and exits (no fallback to seen_jobs); pipeline calls `mark_in_digest` after computing `email_jobs`, inside `if not dry_run` block, before `send_digest`
- `tests/test_db.py` — added `TestDigestTracking` (7 tests): insert, idempotent, empty noop, digest-only filtering, excludes reviewed, untracked date returns empty, title/company fields

**Key decisions**
- "In digest" = `email_jobs` (jobs scoring >= `email_min_score`), not all LLM-evaluated jobs — these are what get emailed and what the user has context to review
- `mark_in_digest` accepts `list[tuple[str, str]]` (id, source pairs), not `list[ScoredJob]` — keeps storage layer free of domain model imports; unwrapping done at call site in `run.py`
- `mark_in_digest` called before `send_digest` — digest jobs are recorded regardless of whether email delivery succeeds
- Empty result on `--review`: prints "No digest jobs recorded for {date}. Either no jobs met the score threshold, or this date predates digest tracking." and exits — no fallback to `get_unreviewed_for_date` (that would show jobs the user never saw, reintroducing the bug)
- Schema migration safe: `CREATE TABLE IF NOT EXISTS` — existing DBs get the new table on next open, old digest dates simply return empty from `get_unreviewed_for_digest`
- `digest_date.isoformat()` hoisted out of list comprehension in `mark_in_digest` — computed once per call

**Test count:** 217 passing

---

## Day 13 — 2026-03-27

**Goal:** GitHub Actions daily scheduler + blocked job board URL fix.

**Files created**
- `.github/workflows/daily_run.yml` — cron `0 6 * * *` (7am CET) + `workflow_dispatch`; pip + HuggingFace model caching; pytest on non-schedule runs; `git commit [skip ci]` + push to persist `data/jobscout.db` and `data/feedback.yaml`; Resend failure email on `if: failure()`; `concurrency` guard to prevent overlapping runs; Node.js 24 opt-in (`FORCE_JAVASCRIPT_ACTIONS_TO_NODE24`)

**Files modified**
- `.gitignore` — replaced `data/` with `data/*` + `!data/jobscout.db` + `!data/feedback.yaml` so DB and feedback file are tracked by git
- `src/jobscout/adapters/jsearch.py` — added `_BLOCKED_DOMAINS` (`stepstone.de`, `xing.com`, `monster.de`) and `_resolve_url()` which substitutes a Google search URL (`site:{domain}`) for apply links from boards that block direct access
- `tests/fixtures/sample_jsearch_response.json` — added jsearch_006 fixture with a StepStone apply URL
- `tests/test_adapters.py` — added `TestResolveUrl` (6 tests) and two new cases in `TestJSearchNormalize`

**Key decisions**
- DB persistence via git commit-back — simple, no extra infra, no secrets in data
- HuggingFace cache keyed on model name only (stable); kept warm by daily runs
- `pytest` skipped on `schedule` trigger (code unchanged between daily runs)
- `job_google_link` from JSearch is undocumented/unreliable — constructed Google search URL from title + company + `site:domain` instead
- Blocked domain list is small and unlikely to grow; LinkedIn/Indeed work fine as direct links

---

## Day 14 — 2026-03-31

**Goal:** Scoring calibration review, JSearch ID stability investigation, fingerprint-based DB dedup, multi-query JSearch.

**Files modified**
- `src/jobscout/evaluation/prompt.py` — Full scoring rubric rewrite:
  - German language promoted from soft `deprioritise` signal to hard `-2 pts` penalty
  - Experience penalty split: `-1 pt` for 2–4yr AI/ML-specific, `-2 pts` for 5+yr; both clarified as AI/ML-specific (general SWE experience does NOT trigger penalty — candidate has 2.5yr SWE)
  - Cloud platform penalty added: `-1 pt` for strong/extensive AWS/GCP/Azure as core competency
  - Step 2 restructured into `2a. Boosts (apply first)` and `2b. Hard penalties (apply to boosted score; boosts do not offset penalties)`
- `src/jobscout/filters/dedup.py` — `_fingerprint` renamed to `job_fingerprint` (now public); `company` param typed as `str | None`; `normalize()` handles `None` via `company or ''`
- `src/jobscout/storage/db.py` — Added `fingerprint TEXT` column to `seen_jobs` with index; backfill on `__enter__` for all NULL-fingerprint rows; `filter_unseen` upgraded to two-step check (ID lookup then fingerprint check); `mark_seen_bulk` now stores fingerprint column
- `src/jobscout/adapters/jsearch.py` — Multi-query support: `fetch()` iterates `profile.jsearch_queries` and calls `_fetch_query` per query; single shared `httpx.AsyncClient` across all queries (avoids repeated TLS handshakes); `_fetch_query` now accepts `client` as a parameter
- `src/jobscout/models.py` — Added `jsearch_queries: list[str]` to `UserProfile` with default `["machine learning engineer in Germany"]`
- `profile.yaml` — Added `jsearch_queries` section with 3 targeted queries replacing the old broad query
- `tests/test_db.py` — 4 new fingerprint tests: `test_fingerprint_blocks_same_job_with_new_id`, `test_fingerprint_does_not_block_different_job_same_source`, `test_fingerprint_stored_on_insert`, `test_backfill_sets_fingerprint_for_legacy_rows`; existing tests updated with distinct titles to avoid fingerprint collisions
- `tests/test_dedup.py` — Import updated from `_fingerprint` to `job_fingerprint`

**Key decisions**
- German as hard -2: previously only a soft `deprioritise` signal — NETCONOMY scored 7/10 despite German being a hard stated condition. Promoted to hard penalty so boosts (+2 max) cannot cancel it.
- Boosts-before-penalties ordering explicit in prompt: prevents "boosted score" from cancelling a hard penalty retroactively.
- JSearch ID instability confirmed empirically: 1/18 overlapping jobs (inovex GmbH) returned a different ID across two concurrent identical queries. In-memory `deduplicate_listings()` already protected the LLM budget within a run; DB `filter_unseen` was unprotected for cross-run re-entry.
- Discard on fingerprint hit (not update): if a job re-enters with a new ID, the existing DB record is left unchanged; the duplicate is silently discarded. Updating the ID would require cascading changes across `feedback` and `digest_jobs` tables for no real benefit.
- Sequential JSearch queries (not concurrent): intentional to avoid free-tier rate limits on JSearch API.
- `job_fingerprint` made public: needed by both `dedup.py` and `db.py`; single source of truth.
- `company: str | None` in `job_fingerprint`: 290/570 adzuna_de rows had NULL company — required to avoid `AttributeError` during backfill.

**Bugs fixed**
- `job_fingerprint(title, None)` raised `AttributeError` on `.lower()` — fixed by normalizing as `company or ''`
- Multiple test failures after fingerprint introduction: all `_make_job()` calls used same title/company → same fingerprint → batch tests broke. Fixed with distinct titles per test.
- `test_backfill_sets_fingerprint_for_legacy_rows` returned `None` with `:memory:` SQLite: in-memory DBs don't persist across `with` blocks. Fixed using `tmp_path` fixture with a file-based DB.
- `test_fingerprint_stored_on_insert` wrong expected value: `_ABBREV` expands `ML` → `machine learning`, giving `"machine learning engineer|acme gmbh"` not `"ml engineer|acme gmbh"`.

**Test count:** 229 passing

---

## Day 15 — 2026-03-31

**Goal:** Scoring calibration monitoring, Adzuna query tightening, email threshold tuning, embedding score floor.

**Files modified**
- `src/jobscout/adapters/adzuna.py` — Tightened `what_or` query: removed `MLOps` and `data scientist` (classical ML noise), replaced with `"LLM RAG generative AI engineer NLP LangChain agentic machine learning"` to better target Marcos's stack
- `profile.yaml` — Lowered `email_min_score` from 5 → 4 (temporary); scores are compressed low due to German language requirement dominating LLM penalties
- `src/jobscout/config.py` — Added `embedding_min_score: float = 0.30` field, overridable via `EMBEDDING_MIN_SCORE` env var
- `src/jobscout/run.py` — Added embedding score floor: jobs below `embedding_min_score` are dropped before LLM evaluation, with a log line showing how many were cut
- `src/jobscout/delivery/formatter.py` — Digest score line now shows both LLM and embedding scores (`Score: 4/10 | Embedding: 0.342`) for empirical calibration
- `src/jobscout/evaluation/evaluator.py` — Fixed Pylance error: added `None` guard on `response.choices[0].message.content` before passing to `json.loads`

**Key decisions**
- Embedding floor set at 0.30 (conservative default): two false positives (Data Scientist — Telespazio, Full Stack PropTech) reached LLM evaluation despite zero skill overlap; root cause was no floor + small hard-filter pool (29 jobs → all 25 LLM slots filled including weak matches)
- Embedding scores logged to digest (not just internal): enables empirical tuning of the floor threshold after a week of runs
- `email_min_score` lowered temporarily: all 25 evaluated jobs scored ≤6/10 this run; German language requirement systematically penalises otherwise relevant roles
- Review `email_min_score` scheduled for 2026-04-07

**Test count:** 229 passing

---

## Day 16 — 2026-04-01

**Goal:** JobSpy adapter (LinkedIn + Indeed via python-jobspy), cron shift, ops runbook, pre-commit hook.

**Files created**
- `src/jobscout/adapters/jobspy.py` — `JobSpyAdapter`: sync-only jobspy library bridged to async pipeline via `run_in_executor`; sequential queries × sites loop with 2s pause between calls; `_safe()` NaN/NaT/namedtuple defence; `_sanitize_raw()` two-pass JSON-safe dict; `_since_to_hours_old()` with 6h buffer + 24h floor; German location post-filter; remote listing rescue via German job board domain check (`_is_german_domain`)
- `tests/test_adapter_jobspy.py` — 68 tests covering `_safe`, `_sanitize_raw`, `_is_german`, `_is_german_domain`, `_since_to_hours_old`, `_map_job_level`, `_normalize` (all field mappings), and fetch failure modes
- `.git/hooks/pre-commit` — warn-only hook: fetches origin and warns if local branch is behind (exits 0, never blocks)

**Files modified**
- `pyproject.toml` — added `python-jobspy>=1.1`; relaxed `numpy>=2.4` → `numpy>=1.26` (jobspy installs 1.26.3)
- `src/jobscout/models.py` — added `jobspy_queries: list[str]` and `jobspy_sites: dict` to `UserProfile`
- `profile.yaml` — added `jobspy_queries` (2 queries) and `jobspy_sites` (indeed + linkedin with per-site caps)
- `src/jobscout/run.py` — imported `JobSpyAdapter`; added `"jobspy"` entry to `_ADAPTER_REGISTRY`
- `.github/workflows/daily_run.yml` — shifted cron from `0 6 * * *` → `0 4 * * *` (GitHub Actions queue adds ~1–2h consistently; targeting ~08:00–08:30 CEST delivery)
- `CLAUDE.md` — added `## Git workflow` rule (always pull before editing); added ops-checks pointer to dev-notes
- `docs/dev-notes.md` — added `## Ops checks` section with sqlite/gh CLI commands for pipeline inspection

**Key decisions**
- Sequential loop (not `asyncio.gather`) for jobspy calls — LinkedIn and Indeed rate-limit aggressively; parallel scrapes trigger blocks
- Location fallback is `""` not `"Germany"` — honest about missing data; `_is_german("")` returns False, which triggers the remote rescue path for German-domain listings
- Remote rescue: listings with no location but `remote_policy == "remote"` and a German job board domain (linkedin.com, de.indeed.com, indeed.de) are kept and tagged `"Remote, Germany"` — these are high-value remote AI roles
- `_safe()` try/except guard: `pd.isna()` raises `ValueError` on namedtuples (Location objects) and `TypeError` on unhashable types — both caught, value returned as-is
- `_sanitize_raw()` two-pass: NaN→None first, then JSON round-trip with `default=str` to coerce numpy scalars and Timestamps

**Dry-run result**
```
Adzuna: 100 listings | JSearch: 60 listings | JobSpy: 11 listings (4 calls: 2 queries × 2 sites)
jobspy/indeed "AI engineer Germany" → 25 scraped, kept after German filter
jobspy/linkedin "AI engineer Germany" → 12 scraped
jobspy/indeed "machine learning engineer Berlin Munich Hamburg" → 0 results
jobspy/linkedin "machine learning engineer Berlin Munich Hamburg" → 12 scraped
Remote rescue fired for 9 linkedin.com listings with no location
```

**Test count:** 297 passing

---

## Spec 4 (#29) — 2026-07-23 — e5 embedding swap + freelance ranking query and eval prompt

**Goal:** Repoint the last three pipeline stages (embed → rank → evaluate) at the freelance
corpus. Closes the FTE→freelance pivot map (#3): every decision A–S is now executed.
Branch: `v2-freelance-pivot` (integration branch; not `main`).

**Files modified**
- `src/jobscout/ranking/embedder.py` — model → `intfloat/multilingual-e5-small`; `query:` / `passage:` prefixes applied **per call site** (`encode_profile`=query, `encode_jobs`=passage, new `encode_feedback`=query); `max_seq_length` set explicitly to 512; profile query gains `ideal_role` + `background` (English-only, `skills.learning` excluded); `_Encoder` Protocol seam so tests can inject a recording encoder and assert the prefixes (their only failure mode is silent underperformance).
- `src/jobscout/ranking/scorer.py` — feedback centroid now goes through `encode_feedback` (`query:`-prefixed, so `feedback_weight=0.2` keeps its meaning).
- `src/jobscout/evaluation/prompt.py` — deleted the 2–4yr, 5+yr, and €80k penalties; added a graded (0–3) ramp-up-risk criterion judged on deliverable evidence, and a flat 3-pt below-100%-remote backstop; kept the German penalty.
- `src/jobscout/evaluation/evaluator.py` — `final_score = llm_score` (blend dropped); `evaluate_jobs` sorts descending by final score, tiebreak `embedding_score`, failed (None) evals sort last without crashing; `top_n` now required (no signature default). **`max_tokens` 256 → 512** (see validation).
- `src/jobscout/config.py` — `embedding_min_score` deleted (field + env read); `top_n` promoted to config (default 25).
- `src/jobscout/run.py` — embedding-floor block removed; `top_n=config.top_n` passed through.
- `src/jobscout/models.py` — `ScoredJob.final_score` comment corrected (no longer a blend).
- `profile.yaml` — `background` / `ideal_role` rewritten positive-only; negatives consolidated into `deprioritise` (mostly deletion — the four entries already covered them); FTE "5+ years senior" entry deleted.
- Stale-model edits: `CLAUDE.md` constraint, `README.md`, CI cache key (`daily_run.yml`), `dev-notes.md` env-var list.
- `docs/adr/0002-freelance-profile-schema.md` — disputed English-only `freelancermap_queries` comment adjudicated (German terms stay) and struck; spec-4 amendment line added.
- Tests: `test_ranking.py` (+recording-encoder prefix/count/max_seq_length seam, cross-language German-ML-beats-English-backend, query composition), `test_evaluation.py` (final==llm, sort/tiebreak/None, ramp-up + no-"5+ years" prompt assertions), `test_delivery.py` (digest order follows final score), `test_config.py` (top_n present, embedding_min_score gone).

**Key decisions**
- **Centroid takes `query:`, not `passage:`** — deliberate deviation from e5's symmetric-task guidance, commented in `encode_feedback`. The tiebreaker is the blend, not the taxonomy: both terms must share a scale for `feedback_weight` to mean 0.2 (O #21).
- **Jobs encoded once** even with feedback present (encode-twice design rejected, O #21) — pinned by a test that counts passage-encodes.
- **Ordering made real**: the sort lives in the evaluator (the stage that produces the score), making `formatter.py`'s long-standing "assumed sorted by final_score" docstring true. The digest was ordered by embedding score before this.
- Did **not** build the bilingual query (F decision 1 superseded by N #19 §5).

**Validation (F #9's ≥5-listing check — a required deliverable)**
- Ran `python -m jobscout.run --dry-run` against **live freelancermap**: 25 jobs fetched → hard-filtered → e5-ranked → Haiku-evaluated. Read all 25 evaluations end to end.
- **Score distribution: 5×8, 4×5, 3×10, 2×2** (range 2–5, four distinct values; nothing ≥6).
- **Ramp-up-risk produces a spread, not a uniform penalty** — the stated risk (Haiku noisy on a harder judgement) did not materialise. Explanations cite it explicitly and graded ("3-point RAMP-UP RISK", "ramp-up risk of 2–3 points", "significant ramp-up risk"), separating e.g. a RAG-adjacent Data Engineer (5) from an owned-ML-platform / SAP-integration role (2–3). **This check passes.**
- **Fluent-German penalty fires on 20/25 (80%) — most rows.** This is the largest driver of the ≤5 compression on an 81%-German DACH corpus, exactly as F's structural argument predicts. Recorded as a **measurement, not a decision**: F did not revisit the German penalty and this spec must not invent that decision — it warrants its own ticket, not a silent edit. (Note: Haiku fires it on *implied* German — location/company — not only "stated condition", which over-fires slightly beyond the rubric's wording.)
- **Remote backstop fires on 8/25 (32%)** from onsite/hybrid signals *in the prose* even though all 25 passed the `remoteInPercent=100` gate — i.e. freelancermap's structured 100% sometimes contradicts a "hybrid, München" description. Working exactly as designed.
- **No day-rate signal surfaced in the evaluated prose** — F decision 5 (rate-in-description) stays closed on this sample.
- **`max_tokens` bug found and fixed.** At 256, the more verbose rubric truncated the JSON mid-string on **19/25** evals (`stop_reason=max_tokens`) — only 6/25 parsed. Raised to **512** → 24/25 parse (one verbose outlier still overflows, fails loudly, and sorts last). Without this the validation was impossible to even read.
- **`email_min_score` review (user-owned value edit — flagged, not changed):** it sits at **4**, which would email 13/25 (all 4s and 5s). With the distribution compressed to ≤5, the natural quality break is at **5** (→ 8 matches). **Recommendation for the user:** consider raising the digest gate to 5. ⚠️ It has **two consumers** — the digest gate (`run.py`) and, via `config.py`, the default `reeval_below` — so raising it to 5 also lifts re-eval volume (jobs scoring <5) from 12 to 17. The compressed distribution is now the evidence P (#22) wanted for **splitting `reeval_below` from `email_min_score`**: the digest wants ~5, re-eval cost wants ~4. Left to the user.

**Test count:** 289 passing (+20 for spec 4)

**Still open before tagging `v2.0.0`:** the integration branch must merge to `main` (this spec closes the map, so that unblocks it), and the `email_min_score` / `reeval_below` split above is a user call. New-ticket candidate: the 80%-firing German penalty.

---

## Fix #44 — 2026-07-30 — re-aim German penalty at deliberately-stated C1+

**Goal:** Close #44. Spec 4's live validation found the fluent-German penalty firing on 20/25
(80%) of the corpus, on *implied* German (location, company, posting language) rather than a
stated requirement — the largest driver of the ≤5 score compression. PR #49 (branch
`fix/44-german-penalty-c1-threshold`) re-aims the trigger at CEFR C1+, with an explicit
carve-out for location/company/posting-language/B2-or-below/level-unstated German, magnitude
kept at −2, still visible-but-ranked-down rather than an exclusion.

**Validation (CLAUDE.md's ≥5-listing check — required before merge)**
- Ran `python -m jobscout.run --dry-run` against **live freelancermap**: 73 raw → 24 hard-filtered
  → sent to Haiku with the new prompt. The Anthropic account ran out of credits partway through
  (9 jobs failed on `credit balance is too low`, 1 more on an unrelated JSON parse error) —
  **14/24 completed**, short of spec 4's 25-listing scale but above the ≥5 floor. Read all 14
  evaluations end to end (`digests/2026-07-30.md`).
- **Fire-rate: 20/25 (80%) → 6/14 (~43%)**, and every firing case cited an explicit C1+ cue —
  `Projektsprache: Deutsch` (×2), `sehr gute Deutschkenntnisse` (×2), `verhandlungssicher`,
  one more C1-implying phrase. No firing traced to location or company alone.
- **Carve-out correctly held the line between language-proficiency and domain-skill German:**
  two rows flagged "German-language NLP/embeddings" as a *skill gap* (a technical requirement)
  without applying the penalty — the rubric's distinct-in-kind case survived contact with a live
  corpus.
- **Score ceiling moved**: before, nothing scored ≥6 (range 2–5). This run reached **8/10, 7/10,
  two 6/10s** alongside the usual spread — direct evidence the penalty, not the ramp-up-risk
  criterion, was the compression's driver, confirming spec 4's structural argument.
- Sample-size shortfall (14 vs. 25) is a real gap against spec 4's scale, accepted rather than
  re-run: the signal (fire-rate magnitude, carve-out precision, score ceiling) was unambiguous at
  14, and topping up credits for 10–11 more calls was judged not worth delaying the decision.

**Decision:** closes #44. The re-aimed rubric ships as validated; #49 is clear to merge.

**Still open:** the `email_min_score` digest-gate value (raise to 5?) needs its own fresh
≥5-listing read now that this retune has moved the distribution again — sequencing per #45's
writeup. Not decided here.

---

## Fix #51 — 2026-07-30 — close the three deferred German-carve-out findings

**Goal:** Close #51, the deferred-findings ledger from `/pr-cycle`'s review of #49. Branch
`fix/51-german-carveout-followups`. Three items, none blocking on their own, but they compound:
`profile.yaml`'s German entry had drifted to a strict subset of `prompt.py`'s SYSTEM_PROMPT clause
(it named location/company and B2-or-below, omitting posting-language and von Vorteil); the rubric
stated no precedence when a C1+ cue and an optional qualifier describe the same requirement; and
the test pinned only 2 of the 4 carve-outs — precisely the two `profile.yaml` still had, which is
why the drift went unnoticed. Both strings reach Haiku in one request, so the subset was a
self-contradiction in a single prompt, not a docs nit.

**Changes:** all four carve-outs + precedence in `profile.yaml`; a PRECEDENCE sentence in
SYSTEM_PROMPT (optional qualifier beats the level — the penalty needs the level AND a non-optional
framing); `test_evaluation.py` pins all four carve-outs plus the new rule; `test_config.py` gains a
lockstep check on the shipped profile so the two copies cannot silently diverge again. 307 passing.

**Validation (CLAUDE.md's ≥5-listing check — required before merge)**
- `python -m jobscout.run --dry-run` against **live freelancermap**: 74 raw → 24 hard-filtered →
  **24/24 evaluated, zero failures**. Full completion, unlike #44's credit-truncated 14/24.
- **Score distribution: 8×1, 7×2, 6×2, 5×6, 4×5, 3×5, 2×3** (range 2–8). The post-#44 ceiling holds;
  no regression from the added prompt text.
- **German penalty explicitly attributed in 7/24 (~29%)** — down from #44's 6/14 (~43%) and spec 4's
  20/25 (80%), though the corpora differ and the drop is not attributable to this change.
- **Carve-out held on the distinct-in-kind case again:** two rows flagged German-language NLP /
  embeddings as a *skill* gap without a proficiency penalty (nemensis, WorkGenius).
- ⚠️ **The precedence rule was NOT exercised.** No listing in this corpus paired a C1+ cue with an
  optional qualifier — "von Vorteil" appears nowhere in the 24 evaluations. The clause is therefore
  shipped as reasoned-but-unobserved; it is a narrowing (it can only suppress a penalty, never add
  one), so the risk of shipping it unvalidated is bounded, but it wants a corpus that contains the
  pattern before it can be called proven.
- ⚠️ **Pre-existing, not introduced here: "Projektsprache: Deutsch" fires the penalty with no CEFR
  level stated** (BLUECHILLED, SThree Intelligente Suche — 2 of the 7). The rubric's own closing
  sentence says level-unstated German is below the bar and must not fire, so these two contradict
  it. #44's validation counted the same pattern as legitimate C1+ cues, so this is inherited, not a
  regression. Arguably the rubric is wrong rather than Haiku: a stated project language is a
  deliberate operational requirement, not merely implied German. **New-ticket candidate.**
- Four further rows list German in `gaps` without the summary attributing a penalty (Tenth
  Revolution, AI Strategist, COMCAVE, Mobile KMP). Two of those are textbook carve-out cases —
  AI Strategist is location-implied and self-describes as "not explicitly stated"; COMCAVE says
  "no level stated". Whether −2 actually applied is **not determinable from the digest**, since
  `gaps` also carries ordinary skill gaps and `--dry-run` skips the DB writes that would let the
  arithmetic be reconstructed. Flagged as a measurement limit, not a verdict.

**Decision:** the three #51 findings are closed as implemented; the ≥5-listing gate passes on scale
(24) and on the unchanged-ceiling check. The precedence clause ships unobserved — stated plainly
rather than papered over.

**Still open:** (1) the `Projektsprache: Deutsch` fire-vs-carve-out contradiction above needs its own
ticket — decide whether the rubric or Haiku is wrong; (2) `email_min_score` (raise to 5?) still
carries over from #44, untouched here.

---

## Fix #56 — 2026-07-30 — pytest resolves `src/` from the tree it was started in

**Problem:** the editable install (`__editable__.jobscout-0.1.0.pth`) is a plain path entry pointing
at the main checkout. A `pytest` run started from `.claude/worktrees/<name>/` therefore collected the
worktree's `tests/` and imported the **main checkout's** `src/jobscout` — two trees in one run, with
nothing in pytest's output naming either. Hit twice during the #51 session: once as a false red that
cost a debugging detour (a correct new assertion failing against stale source), and latently as a
false green, which is the dangerous direction — every assertion still executes, just against code you
are not editing.

**Changes:** `pythonpath = ["src"]` under `[tool.pytest.ini_options]`. It is resolved relative to
rootdir and prepended to `sys.path`, so each run picks up the `src/` of whichever tree pytest was
invoked from; the `.pth` entry stays as a fallback. Added
`test_repo_invariants.py::test_suite_imports_src_from_this_tree`, asserting the imported
`jobscout.__file__` sits under the tests' own `src/`. That module already exists for invariants with
no code seam, and this is the same shape.

⚠️ **Corrected during review:** the first draft of this entry claimed "no other test in the suite can
notice". That is false. Re-running the full suite with `-o pythonpath=` fails **two** tests, the
second being `test_evaluation.py::test_system_prompt_ranks_optional_qualifier_over_c1_cue` — issue
#56's original reproduction, failing because the main checkout currently sits on a branch without
#53's PRECEDENCE clause. The accurate claim is narrower and is the one that actually motivates the
tripwire: it is the only test that fails *reliably*. Which other tests notice depends entirely on how
the two trees happen to differ that day — today two, after the next merge possibly zero. That
contingency is the whole danger, so a guard that does not depend on it is what was needed.

**Verification**
- Full suite from the worktree, `PYTHONPATH` unset: **308 passing** (307 + the new tripwire).
- Tripwire proven to fire, not merely pass: re-run with `-o pythonpath=` (simulating the setting's
  removal) fails with both paths named in the message.
- Duplicate `sys.path` entry is harmless where rootdir `src/` and the install target coincide —
  `importlib.metadata.version` and the `jobscout` console-script entry point both still resolve from
  dist-info, and nothing in `tests/` or `src/` reads installed metadata.
- CI: `tests.yml` and `daily_run.yml` both `pip install -e ".[dev]"` from the checkout root, so
  rootdir `src/` *is* the install target — the setting is a no-op there. This is also the same
  condition as the issue's "full suite from the main checkout" check, so CI covers both.

**Side benefit:** the suite no longer depends on an editable install existing, so a fresh clone can
run it without `pip install -e .`.

**Still open:** the fix covers pytest only. Any other entry point started from inside a worktree — a
bare `python -m jobscout.run`, a REPL, pyright — still resolves `jobscout` to the main checkout. So
"tests pass in the worktree" does not imply "running the pipeline in the worktree uses the worktree's
code". Out of scope for #56; noted in `docs/dev-notes.md` so it is not rediscovered the hard way.

---

## Fix #55 — 2026-07-30 — the deferred findings from #53's review

**Goal:** Close #55, the deferred-findings ledger from `/pr-cycle`'s review of #53 — the PR that
closed #51. Two of the four items are one piece of work, and they are the same defect #51 existed
to close, reintroduced one layer up.

**The defect, precisely:** #51 added `assert "von Vorteil" in SYSTEM_PROMPT` to pin the Do-NOT-fire
carve-out, and in the same commit added a PRECEDENCE example containing the words
`"verhandlungssicheres Deutsch von Vorteil"`. The assert was satisfied by the example, not by the
entry it named — so the carve-out could be deleted from the prompt with the suite still green
(verified by mutation, below). Meanwhile `test_config.py`'s "lockstep" test never read
SYSTEM_PROMPT at all; it asserted substrings on the profile side only. Neither direction of drift
was actually guarded.

**Changes:**
- `tests/test_config.py` gains `GERMAN_CARVE_OUTS`, a seven-row table pairing each carve-out's
  SYSTEM_PROMPT marker with its `profile.yaml` marker, asserted against **both** strings. The two
  are worded differently on purpose (the prompt instructs, the profile states a preference), so a
  literal comparison is impossible — the table is the seam. A fifth carve-out is one row here and
  nowhere else. A second test asserts each prompt marker matches *exactly once*, which is the
  self-satisfaction failure mode above, now unrepresentable.
- `test_evaluation.py` sheds its four carve-out asserts; keeping them would mean a fifth carve-out
  needs updating in two places, which is the drift being fixed.
- **`config.py:_load_config` read `profile.yaml` with a bare `open()`.** Filed as a nit; it is not.
  On Windows (cp1252) the German entry's em dash decoded to `â€"` and that mojibake shipped to
  Haiku on every local run. It never raised and Linux CI defaults to utf-8, so nothing caught it.
  `run.py:_sync_feedback` had the same bug against `feedback.yaml` — not in the ledger, found while
  fixing this one. It is a symmetry fix: the file is written utf-8 with `allow_unicode=True`, so it
  must be read utf-8 too. ⚠️ **Corrected during review:** this entry first called that instance
  *worse* than the `profile.yaml` one, because "umlauts in German job titles are undecodable under
  cp1252". False — `feedback.yaml` only ever holds `{id, source, status}` (`run.py:63`): IDs, source
  slugs and a fixed status enum, all ASCII. The title carrying the em dash goes to the console
  prompt, never to the file. The fix stands on symmetry and on making the schema safe to widen, not
  on a decoding failure that can currently occur. Same failure mode as #51's overclaim, one layer
  further out: a plausible severity story asserted without checking what the file actually holds.
- `build-log.md` separator at the old line 581 had no blank line before `---`, so GitHub rendered
  the preceding line as an H2 and swallowed the divider.

**Validation:** 322 passing, up from 307; 323 after `main` merged in, which adds #56's tripwire. No Haiku run — no prompt text changed,
so #51's ≥5-listing validation still holds. Three mutation checks instead, each reverted after:
delete the `von Vorteil` carve-out from SYSTEM_PROMPT → 2 failures; drop `posting language` from
`profile.yaml` → 1 failure; revert the `encoding="utf-8"` → the mojibake test fails. Guards that
have never been seen red are not evidence.

**On the worktree import trap:** this session hit it too — a bare `pytest` here reported a spurious
failure against the main checkout's `src/` before it was spotted, and the workaround (`PYTHONPATH=src`)
was briefly written into dev-notes by this PR. **#56 fixed it properly** in the meantime, via
`pythonpath = ["src"]` in `pyproject.toml` plus a tripwire test, so that dev-notes section was removed
when `main` merged in — it documented a defect that no longer exists. See the #56 entry above.

**Still open:** both carry-overs from #51 are untouched — the `Projektsprache: Deutsch`
fire-vs-carve-out contradiction, and `email_min_score`. The precedence clause remains
reasoned-but-unobserved; no new corpus was read here.

---

## Fix #54 — 2026-07-30 — grade the German penalty: −1 for a declared working language

**Goal:** Close #54. Branch `fix/54-projektsprache-middle-band`. `Projektsprache: Deutsch` states a
language but **no CEFR level**, so the clause's own closing sentence ("no level stated → do NOT
apply this penalty") said carve-out while Haiku applied the full −2 — 2 of the 7 fires on #51's
corpus. Inherited from #44, not a regression. Of the three options in the issue, **option 3** (a
middle band) was chosen: it is the only one that keeps #44's premise — an unstated level never buys
the full penalty — while conceding what Haiku got right, that a declared working language is a
deliberate operational statement rather than incidental German.

**Changes**
- `prompt.py`: the German clause is now graded `REDUCE by 1–2 pts`, in the shape RAMP-UP RISK
  already uses in the same rubric. **2 pts** — deliberately stated C1+ (cue list unchanged);
  **1 pt** — German declared as the language the work is conducted in with no level
  (`Projektsprache: Deutsch`, `Arbeitssprache Deutsch`); **0 pts** — everything else, all five
  carve-outs intact. The catch-all now reads "no level stated **and no working language declared**",
  which is the sentence that was contradicting observed behaviour.
- Two doors the grading opens, closed in the same clause: **the bands are exclusive** (a C1+ listing
  that also declares a project language scores 2, never 2+1 — otherwise this re-inflates the fire
  rate through a third door), and **PRECEDENCE now covers either band**, so
  `"Projektsprache Deutsch, Englisch ebenfalls möglich"` does not fire. That second one is not
  hypothetical: BLUECHILLED's own #51 rationale keyed on the phrase *"with no fallback"*.
  ⚠️ **Corrected by #65 (entry below):** the example in that last sentence is wrong and was wrong
  when written. A second declared language is not an optional qualifier on the same requirement, so
  it never was an instance of the PRECEDENCE rule — and `3030001` states `Projektsprache: Deutsch
  und Englisch` and **did** fire the 1-pt band in this very run, which is recorded four bullets
  down. The claim and its own counter-evidence sat in the same entry; the review round caught it,
  this session did not.
- `profile.yaml` rewritten in lockstep — both bands, all five carve-outs, the precedence rule.
- `test_config.py`: the band is a **fire** cue, not a carve-out, so it does not belong in
  `GERMAN_CARVE_OUTS`. It gets its own two-row `GERMAN_FIRE_BANDS` table, unioned into the same
  two parity tests — it drifts the same way and earns the same guard.
- 328 passing, up from 323.

**Guards seen red before being trusted** (the #58 entry's precedent — a guard never observed failing
is not evidence). Delete `"Projektsprache: Deutsch"` from SYSTEM_PROMPT → 3 failures; change
`profile.yaml`'s "declared working language" to "declared project language" → 1 failure. Both
reverted.

**Validation (CLAUDE.md's ≥5-listing check — required before merge)**

An accidental first run produced a **same-corpus baseline on the old prompt** (see the import trap
below), so this is a controlled before/after rather than a bare after: same 75-listing fetch, same
21 survivors, ~90 seconds apart, only the rubric differs.

- 75 raw → 21 hard-filtered → **21/21 evaluated, zero failures**, both runs.
- **Score distribution unchanged in shape:** old `2×8, 2×7, 1×6, 6×5, 4×4, 3×3, 3×2`; new
  `2×8, 2×7, 1×6, 6×5, 5×4, 3×3, 2×2`. Range 2–8 both; the post-#44 ceiling holds; no compression.
- **The bug reproduced on the baseline and is gone on the new run — same listing, same corpus.**
  `3027789` (KI-Services) old: *"the role explicitly states 'Projektsprache: Deutsch' as a
  non-optional frame, and the candidate profile does not confirm C1+ German ability, triggering a
  2-point penalty"*. New: *"German as project working language — candidate is B2, role declares"*,
  at the 1-pt band. `3025659` (SThree, Intelligente Suche — one of #54's two exhibits) old:
  *"'verhandlungssicheres Deutsch' implied by role setup"* — the fabricated level the issue called
  out; new: *"a declared working language (Projektsprache: deutsch) creates modest friction"*.
  **No row in the new run asserts a level the listing does not state.**
- **Both bands exercised:** −2 on 5 rows (`muttersprachlichem Niveau`, `Sehr gute Deutschkenntnisse`
  ×2, explicit C1, `verhandlungssicher`); −1 on 7 rows. So the *attribution* rate rose from #51's
  7/24 (~29%) to ~12/21 (~57%) while the **full**-penalty rate fell to 5/21 (~24%). That is the
  trade option 3 buys and it should be read as intended, not as regression: more rows touched, less
  damage each. Option 1's "re-inflating the fire rate" risk landed on the −1 band, which is where it
  was aimed.
- **Carve-outs held against the new band** — the risk being that a −1 for "declared working language"
  swallows the "posting written in German" carve-out. It did not: `3029863` (*"job posted in German
  with no stated level"*) and `3029652` (*"working language of project not specified at a level"*)
  both reasoned to no penalty. `3029231` again flagged German-language embeddings as a *skill* gap
  with no proficiency penalty.
- ⚠️ **Precedence still unobserved, now for both bands.** No listing paired a firing cue with an
  actual optional qualifier. `3030001` states `Projektsprache: Deutsch und Englisch` and Haiku fired
  the 1-pt band, reading a second declared language as not a fallback — defensible, but it is not
  the `von Vorteil` shape the rule is written for. Same status as #51: shipped reasoned-but-unobserved,
  bounded because it can only suppress a penalty, never add one.
- ⚠️ **Individual score moves are NOT attributable to this change.** `evaluator.py` sets no
  `temperature`, so sampling is at the API default of 1.0. 6 of 21 scores moved between the runs,
  ±1 in both directions, **including `3022972` which has no German signal at all** — so the
  run-to-run noise floor is at least ±1 and swamps a 1-point band on any single row. What is
  attributable is the *stated rationale*, which moved in the intended direction on every German row.
  Proving the arithmetic would need repeat runs at the same prompt, or the DB writes `--dry-run`
  skips.

**On the worktree import trap — a second live instance, and this one had teeth.** #56 fixed
`pytest`; a bare `python -m jobscout.run` inside a worktree still resolves through the editable
`.pth` to the **main checkout**, exactly as `dev-notes.md` warns. The first validation run therefore
evaluated the *old* prompt while appearing to validate the change — a false green of the dangerous
kind, caught only because the digest was written to the main checkout's path. It also **overwrote
`digests/2026-07-30.md` in the main checkout**, clobbering the artifact from that morning's #51 run
(gitignored and untracked, so nothing in git was touched; #51's findings survive in the entry
above). Correct invocation from a worktree is `PYTHONPATH=src python -m jobscout.run`. The salvage
is that the clobbering run *is* the old-prompt baseline this entry rests on.

**Still open:** `email_min_score` (raise to 5?) carries over untouched from #44 and #51. The
precedence clause wants a corpus containing a `von Vorteil`-shaped qualifier before it can be called
proven.

---

## Fix #65 — 2026-07-30 — the German clause's header range and its precedence example

**Goal:** Close the two non-blocking findings from `/pr-cycle`'s round-1 review of #63, folded into
one PR because they sit in the same clause and therefore share one validation run. Branch
`fix/65-german-clause-header-and-precedence-example`, cut from #63's head.

**Changes**
- **Header range.** The clause read `REDUCE by 1–2 pts` over a body whose lowest band is
  `0 pts — everything else`. The sibling RAMP-UP RISK clause writes `0–3` for exactly this reason:
  stating a floor of 1 invites reading *any* German signal as worth at least a point, which is the
  over-firing #44 and #54 both removed. Now `0–2`.
- **Precedence example.** `"Projektsprache Deutsch, Englisch ebenfalls möglich"` was offered as an
  instance of "an optional qualifier beats the level cue". It is not one — a second declared
  language is not a qualifier on the same requirement, it is a second requirement. The example is
  now `"Deutsch als Projektsprache von Vorteil"`, which is a real instance, and the two-language
  case is stated explicitly as **firing** the 1-pt band rather than left to be inferred.
- Tests pin both: the header string with its `0–2`, the presence of the `0 pts` band, the new
  example, and the two-languages sentence. 328 passing (unchanged — assertions were rewritten, not
  added).

**Validation (fresh ≥5-listing run, baseline = #63's run on the same day's corpus)**
- 75 raw → 21 filtered → **20 evaluated** (`3029231`/nemensis left the source between runs; 20 of
  #63's 21 survive, none new).
- Distribution: `1×8, 2×7, 3×6, 2×5, 6×4, 3×3, 2×2` vs #63's same-20 `1×8, 2×7, 1×6, 6×5, 5×4,
  3×3, 2×2`. Range 2–8 unchanged. 4 of 20 scores moved, ±1 — inside the noise floor established in
  the #63 entry, so not attributable either way.
- **The new two-languages sentence was exercised.** `3030001` (`Projektsprache: Deutsch und
  Englisch`) fired the 1-pt band and its rationale now reads *"project runs in German and English
  (declared working language); candidate is B2, role does not state a C1+ req"* — the behaviour the
  sentence codifies, previously only inferred.
- **A band was cited by number for the first time.** `3025659`: *"the declared working language
  (Projektsprache: Deutsch) applies a 1-pt penalty (no level stated, but a deliberate operational
  declaration)"*. That is the graded clause being read as written, not reconstructed by us from a
  score.
- **The 0 band held on an implicit working language.** `3029221` — *"no CEFR level stated but
  working language is implicit"* — took no German penalty this run, where #63's run had penalised
  it. Implicit ≠ declared is exactly the line the clause draws, but note this row moved *because*
  Haiku re-read it, not provably because of the header change.
- ⚠️ Same measurement limit as every run since #44: `--dry-run` skips the DB writes, so the
  arithmetic behind any single score cannot be reconstructed from the digest. Rationale text is the
  evidence; the numbers are not.

**Process note.** Both findings came from `/pr-cycle` round 1 on #63 — an independent subagent
reading the same clause this session had just written and validated. Neither was a bug in behaviour;
both were the prompt saying something other than what the run showed. The precedence overclaim had
its own counter-evidence sitting four bullets below it in the same build-log entry, which is the
kind of thing an author does not see.

**Still open:** #65 left **two** unticked items, not one — this line named only the second and is
corrected here (the omission was itself a deferred finding, #67's first). They are: (1) the
`tests/test_config.py` naming nit, where `GERMAN_FIRE_BANDS` is unioned into a class, test name and
failure message that all say "carve-out", so a dropped fire band reports as a dropped carve-out —
**still open**; and (2) `email_min_score`, then more load-bearing than before since a −1 band puts
more rows on the 4/3 boundary the digest gate sits on — **now settled at 5**, see the 2026-07-31
entry below.

---

## Fix — 2026-07-31 — raise the digest gate to `email_min_score: 5`

**Goal:** Settle the `email_min_score` value, carried unresolved through #44 → #51 → #65 and flagged
in ADR 0002 as "deliberately not given a number". User decision: raise 4 → 5.

**Changes**
- `profile.yaml`: `email_min_score: 4` → `5`, with the rationale and the measured numbers written at
  the value rather than left in a build-log entry nobody diffs against.
- `tests/test_config.py`: `test_defaults_to_standalone_constant_not_email_min_score` carried a
  comment asserting "shipped email_min_score is 4 today". This change makes that false, so it is
  rewritten. Worth noting *why* the test survives unchanged: while the gate sat at 4 it coincided
  with `DEFAULT_REEVAL_BELOW`, so a still-coupled config would have passed that assert. At 5 the two
  differ and the assert now discriminates on the shipped profile alone — the change strengthens the
  test it invalidated the comment on.
- `docs/adr/0002-freelance-profile-schema.md`: annotated in place, per the convention that entry
  already uses. Both halves of its ⚠️ flag had expired — the `reeval_below` coupling it warns about
  was dissolved by #45, and the distribution it called unknowable has since been measured twice.

**Evidence — from the recorded runs, not a fresh one**
- #65's run (2026-07-30, 20 evaluated): `1×8, 2×7, 3×6, 2×5, 6×4, 3×3, 2×2`. A gate at 4 emails 14
  rows; at 5 it emails 8.
- #63's run on the same corpus: `1×8, 2×7, 1×6, 6×5, 5×4, 3×3, 2×2`. Gate at 4 emails 15; at 5
  emails 10.
- So the raise cuts the emailed set by roughly a third to two-fifths, and in both runs it removes the
  single largest band. That is the intended direction — the tool exists to return fewer, better
  matches — and nothing is lost: everything under the gate is still written to the daily digest file.
- ⚠️ **The recorded #65 distribution sums to 19, not the 20 evaluated.** One row is unaccounted for
  in the transcription. It cannot change the conclusion (a single row moves either count by one) but
  the figures above are approximate for that reason, and the gap is noted rather than smoothed over.

**No fresh validation run.** CLAUDE.md's ≥5-listing gate is scoped to changes to the *LLM prompt*;
this is a delivery threshold read after evaluation, and it cannot move any score. The two runs above
already measure the distribution it cuts against. A fresh run was also not available here — the
pipeline needs an API key and the DB survives only in the Actions cache, not locally.

**Deliberately not touched:** `docs/session-state.md` lines 42/50 still record the gate at 4 with a
2026-04-07 review checkbox. That file is **closed** (2026-07-22) and kept as a historical record of
the FTE era; CLAUDE.md says not to update it, so it keeps saying what was true when it was written.

## Fix — 2026-07-31 — three deferred test nits, bundled

Three trivial deferred findings, test-file-only, closed in one PR because separately they were
three PRs' worth of ceremony for about thirty lines. None touches pipeline behaviour, and none
touches the LLM prompt — so the ≥5-listing validation gate does not apply, which is why they were
deferred rather than folded into the PRs that found them.

**#65 — the German parity guard was named for half of what it checks.** `GERMAN_FIRE_BANDS` is
unioned with `GERMAN_CARVE_OUTS` into `GERMAN_CLAUSE_ROWS`, but the class, the test and two failure
messages all said "carve-out", so a dropped *fire band* reported as a dropped *carve-out* and sent
the reader to the wrong half of the prompt. Renamed to `TestGermanClauseParity` /
`test_clause_row_is_present_on_both_sides`; parametrisation, markers and assertions untouched.

**#74 — `_the_one_bypass` indexed a list it had not proved was one.** It asserted non-empty, then
returned `actors[0]`. A truthy non-list passes the emptiness assertion and raises `KeyError` on the
index, so the reader gets a traceback instead of the message written directly above it. Shape is now
checked first, pointing at `test_bypass_actors_is_a_list_that_was_actually_read`, which already owned
that failure. Noise, not correctness — the shape was caught either way.

**#76 — nothing enforced the byte-identity `test_required_checks.py`'s header claims.** That file is
a copy of a `gh-repo-baseline` template and its header says fixes belong upstream "or they are lost
on the next copy". #75 recorded the upstream sha in the header, which was the precondition for
automating this. `TestTheCopiedGuardWasNotEdited` now pins a sha256 of the guard below its header
(newlines normalised), that the header still names the sha the hash is anchored to, and that the
split takes a body rather than the whole file.

**What that check deliberately does not do.** It attests that the local copy is *unmodified*; it does
**not** verify it against upstream. The hash is recorded by whoever does the copy, so it is a
self-attestation. Proving identity needs the template at that sha — a network fetch, which belongs in
a CI step rather than in pytest. Upstream's own `TestTheLiveGuardMatchesTheTemplate` gets away with a
plain file diff only because it holds both copies in one repo; downstream cannot. The class docstring
and the failure message both say this outright, so a green tick cannot be misread as "we match the
baseline". The weaker check was chosen on purpose: the realistic failure here is a session fixing a
bug *in* the copied guard instead of upstream, and #76 has three such upstream-owned bugs open
against that very file. Tamper-evidence catches exactly that, for one constant and no network.

Verified by mutation rather than by assertion-counting: a one-character body edit fails only the hash
test, a stale header sha fails only the sha test, a wholesale CRLF rewrite fails nothing, and a
deleted header trips the vacuity check. `tests/test_required_checks.py` is not edited by this work —
it is not this repo's to edit.

Suite: 379 → 382 passing.

## Fix — 2026-07-31 — re-copy the guard at upstream `ae78c6b3`

`gh-repo-baseline` PR #14 merged the same day, moving the template from `130a56a5` to
`ae78c6b3` and growing it 1099 → 1290 lines. This is the re-copy, plus the pin update that
has to travel with it.

**First live exercise of `TestTheCopiedGuardWasNotEdited`**, added in #79 about an hour
earlier. It went red on the re-copy exactly as designed — the hash it pins is a hash of the
old body — and its failure message is what specified the commit's contents: header sha,
`_GUARD_UPSTREAM_SHA`, `_GUARD_BODY_SHA256`, together, in one commit. The mechanism worked
on the first occasion it could have failed to.

**Procedure** (from #81 § C, which exists because this is easy to get subtly wrong):

1. Verified the pre-copy file differed from the template at `130a56a5` by exactly the two
   documented per-repo edits — so the header's claim was still true at the moment it was
   relied on, rather than assumed.
2. Re-copied from `ae78c6b3`, reapplying `_WORKFLOW` → `tests.yml` and the `"Tests"`
   assertion in `test_step_names_are_not_collected`.
3. Verified the result differs from `ae78c6b3` by exactly those two edits, same shape.

**A bug worth recording, because the second attempt only exists because of it.** The first
attempt lifted each per-repo edit by walking back over the contiguous comment lines above
its anchor in the live file. That over-captures: one of those comment lines was
*template-owned*, present in the new template too, so the copy ended up with it twice. The
fix is to compute the per-repo delta against the **old** template — our comments minus the
ones the template already carried above the same anchor — and to assert afterwards that
every line of the result is either in the new template or is per-repo, and that no per-repo
comment appears twice. Lifting the edits programmatically rather than retyping them is what
made the duplicate visible in a diff instead of shipping.

**What the re-copy actually resolved,** checked against the new file rather than inferred
from upstream PR titles (#81 § C step 4 asks for exactly this, and the answer differs from
what the titles suggest):

- `_COMMENTED_EVENT:trailing-note-and-indent` — **half.** The trailing-note half is fixed:
  the regex lost its `\s*$` so `# workflow_run:  # off for now` is now recognised. The
  indent half is not — `_COMMENTED_EVENT` and `_EVENT_KEY` still hardcode `^  ` (two
  spaces). That is upstream #13's job and it is still open.
- `_job_contexts:matrix-refusal-one-indent` — **not resolved.** Still
  `re.match(r"^      matrix\s*:", line)`: one hardcoded indent, no quoted keys, no inline
  flow mappings.
- `_trigger_branches:filter-name-any-depth` — **not resolved.** (Not *untouched*: `_trigger_branches`
  itself was substantially rewritten upstream between the two shas, 7253 → 12013 characters. What is
  unchanged is the `^\s{3,}` filter-key behaviour this item is about — an earlier revision said
  "not touched by this copy", which overreached.)
  A first draft of this entry claimed it was resolved "by the opposite mechanism", reading the
  docstring's any-indent rationale as evidence of a change. It is not one: `^\s{3,}` is
  byte-identical at `130a56a5`, at `ae78c6b3`, and in the pre-copy file, so that behaviour
  predates this re-copy entirely. The item asked for the filter name to be bound to the
  event's own indent level, and nothing here attempts that.

  Caught by the `/pr-cycle` round-1 review of #82, as a blocking finding: left in, it would
  have ticked an open tracker item that was never started. Worth recording because of where
  it sits — this very section exists to check resolutions against the file rather than infer
  them from upstream PR titles, and the inference still got in, one level down, from a
  docstring instead of a title. Diff the code, not the prose about the code.

Suite: 382 → 387. The five net-new tests are the template's own and pass unchanged. They do
**not** exercise this repo's `tests.yml`: all five are `tmp_path` unit tests of
`_trigger_branches` over synthetic workflows. An earlier revision of this line said they
"pass against this repo's `tests.yml`", which claimed a kind of coverage they do not provide.

## Ops — 2026-07-31 — the daily run is live again, and the first post-pivot digest landed

No code changed. This entry exists because the pipeline had been **silently not running for
19 days** and nothing in the repo said so.

**The cause was not in the repo.** `daily_run.yml`'s `schedule:` has been armed in the file
since spec 3 registered the freelancermap adapter (`391aab4`), but the workflow *object* was
`disabled_manually` at the GitHub level — turned off during spec 1's dark period and never
clicked back on. The YAML reads as healthy, `git log` shows the re-arm, and CI is green; the
only place the truth was visible is `gh workflow list --all`. Last scheduled run before today
was **2026-07-12**, and every run in the history predates the pivot, so the contract-era
pipeline had never once executed on a schedule.

Two records had gone stale in the way this repo keeps getting caught by:

- Spec 3's closure note in the Wayfinder (#3) said the cron was *"armed but dormant —
  scheduled workflows fire only from the default branch ... at which point it needs a working
  API balance for Haiku evaluation"*. Both conditions were discharged (the pivot reached
  `main` at `v2.0.0`; the balance is funded) but the note still read as an open blocker.
- Ticket I (#13)'s execution constraint said the cron was *"disabled only at GitHub level →
  re-arms on fork/click"*. Accurate when written, and precisely the thing nobody clicked.

**Verified end to end** by a `workflow_dispatch` run
([30656471332](https://github.com/marcosfsousa/agentic-job-hunter/actions/runs/30656471332),
4m59s, green). Dispatch rather than waiting for the cron was deliberate: `Run tests` is gated
`if: github.event_name != 'schedule'`, so a dispatch run exercises `pytest` *and* the pipeline,
whereas the scheduled run tomorrow would have been the first execution of post-pivot code with
no test gate in front of it.

| Stage | Count |
|---|---|
| Ingested (freelancermap) | 75 |
| After dedup | 74 |
| After hard filter | 22 |
| Emailed (`match_score >= 5`) | **8** |

`Digest emailed to *** (id=ded027c1-ad3a-4b6d-af92-cf93c939db1a)` — delivery confirmed in the
inbox, not merely accepted by Resend. Three things that were assumed are now measured:

- **The Anthropic balance covers Haiku evaluation.** Spec 3 flagged this as an open risk after
  the credit balance emptied mid-review, noting the OAuth switch covers CI review only and not
  the pipeline. Evaluation completed, including the re-evaluation pass on 6 listings scoring
  below `reeval_below: 4`.
- **`email_min_score: 5` does not starve the digest.** Raised 4 → 5 earlier the same day; 8
  listings cleared it on the first run at the new gate. The concern recorded in #78 is about
  the gate's *second* consumer (the `--review` feedback loop), which this does not address.
- **The apply links work.** Spec 3 found `url` null on 22/22 because the real path is
  `links.project`, so every FTE-era digest entry linked to the freelancermap homepage. Top
  match opened the listing directly, no login wall. First confirmation of that fix against a
  delivered email rather than a fixture.

⚠️ **Expect tomorrow's digest to be much smaller, and do not read that as a break.** Today
logged `filter_unseen: 75 -> 75` — a cold DB cache, so every listing was new. This run saved
`jobscout-db-30656471332`, so dedup starts working from tomorrow and only genuinely new
postings survive. Zero on a quiet day is correct behaviour. The failure mode actually worth
alarming on is several consecutive green runs logging `Email skipped - no jobs scored >= 5/10`
while freelancermap is still posting — which is the silent-success shape Q (#23) exists to
eliminate, and which the raw-ingest floor only catches at the *ingest* end, not the gate end.

Delivery time will drift: the cron is `15 3 * * *` and the observed Actions queue delay has
historically run 2.5–5.5h, which is what that time was calibrated against.

## Fix #89 + #67 — 2026-07-31 — three deferred prompt findings, bundled behind one validation run

Bundled deliberately. Two of #89's three deferred items and the one item left open on #67 are
all `SYSTEM_PROMPT` text edits, and each was deferred for the *same* stated reason: editing the
prompt re-opens CLAUDE.md's ≥5-listing validation gate. Landed separately they would have cost
three validation runs to answer one question, so they ship together and share one before/after.

**The three edits**

- `stale-3-months-anchor` (#89) — the ramp-up clause hardcoded *"the candidate has 3 months
  hands-on AI engineering on top of 2.5 years professional software engineering"*. #88 removed
  exactly that claim from `profile.yaml:background`, so prompt and profile were disagreeing
  inside a single request to Haiku. The clause now grades against the profile text the request
  already carries. `profile.yaml`'s own note flagged this second copy as `— open`; it is closed
  there in the same commit.
- `python-collides-with-generic-skill-rule` (#89) — `matching_skills` named Python as the
  example of a *generic* skill to deprioritise while #88 promoted Python into `skills.strong`
  and added three Python-backend `target_roles`. `Python` is dropped from that example list;
  `Docker, SQL` remain. The neighbouring "prefer the strong list" rule already resolves the
  tiebreak once Python is not named as a counter-example.
- `band-widening-only-in-precedence-para` (#67) — the 1-pt German band defined the cue as
  German being *"THE language the work is conducted in"* while the precedence paragraph said
  *"a language"* and fired on two. The widening now lives in the band definition, and the
  precedence paragraph keeps only the point that is genuinely about precedence.

**Validation (CLAUDE.md's ≥5-listing check — required before merge)**

Run as a controlled before/after, not a bare after: same 58-listing filtered pool fetched once
and cached, same ranking, same model, only `SYSTEM_PROMPT` differing between arms. 25 listings
per arm, matching #88's scale.

```
                        OLD (origin/main)        NEW (this change)
parsed                  25/25                    24/25
distribution            8x2 7x2 6x3 5x9 4x5 3x4  8x2 7x2 6x4 5x7 4x3 3x6
mean                    5.00                     4.96
>= email_min_score 5    16/25                    15/24
```

**21 of 25 listings scored identically; 3 moved by ±1.** The rubric is not destabilised.

The single NEW-arm parse failure is **not** a prompt regression. Listing 3003311 was re-run 5×
under the new prompt: 4/5 parsed, score stably 5 in every parse, and 5 in the OLD arm too. Its
explanations run 780–930 chars — the known JSON-truncation-at-`max_tokens` behaviour this file
already records, on a verbose listing, not a new failure mode.

Per-edit evidence, since a distribution alone cannot tell three edits apart:

- **Edit 1 fired.** Year-count phrasing in explanations and gaps fell 12 → 7 mentions. The
  remaining 7 are correct: they read "2.5 years" out of `profile.yaml:background`, which still
  says it, rather than out of a constant compiled into the prompt. That is the whole point of
  the edit — one source, and it is the profile.
- **Edit 2 is a consistency fix, not a behaviour change.** Python was named in `matching_skills`
  on 14 listings under OLD and 15 under NEW. Haiku was already surfacing it; the prompt was
  simply contradicting the profile while it did. Recorded plainly because the finding's own
  framing implied suppression that the measurement does not show.
- **Edit 3 changes no behaviour, and the main run did not exercise it at all.** Both listings in
  the 58-pool that declare German alongside another language rank *below* the top-25 cut, so
  they were never evaluated. Rather than ship the edit unexercised they were run directly, 3×
  per arm: `Deutsch und Englisch` and `Deutsch, Englisch` both scored 5/5/5 under **both**
  prompts, with German named in gaps 3/3 in both. #67 predicted exactly this — *"Haiku already
  reads it the wide way"* — and this is the evidence for it. The edit makes the band text agree
  with behaviour that was already correct.

**Test guards.** Suite 389 → 389 (two assertions added to existing German-clause tests, no new
test functions). Both new guards were mutation-checked: reverted against `origin/main`'s prompt
they fail, and they fail for the right reason. A first draft asserted the bare string
`"Projektsprache: Deutsch und Englisch"`, which **also appears in the precedence paragraph** and
so would have passed against the pre-#67 prompt while guarding nothing — replaced with the
band's own sentence. Recording it because it is the vacuity failure #81/#86 keep finding.

## Measurement #89 — 2026-07-31 — do the Python-backend `target_roles` dilute the ranking query?

#89's third deferred item could not be settled by reading the code — the review said so
explicitly: it needs "a ranking-quality measurement, not an edit". So it was measured. The
same instrument answers the `top_n` question #88 left open, which is why they were run together.

**Method.** One live freelancermap fetch at production defaults (`max_results=250`, 9 queries),
cached to disk so both arms score a byte-identical corpus: `132 fetched -> 128 dedup -> 58
filtered`, reproducing #88's funnel exactly. Job vectors do not depend on the profile, so they
are encoded once and dotted against both profile query vectors — which is what `rank_jobs` does
with `feedback_docs=None`, the production state today (`jobscout.db` is empty, so there is no
feedback centroid to blend). DB-free throughout: the run must not mark today's listings seen and
starve the scheduled run.

- **A** — `target_roles` as shipped by #88 (10 titles)
- **B** — the three Python-backend titles removed (7 titles, the pre-#88 ML-only list)

**Result — the titles move the query, barely, and the swap they cause is inside the noise.**

```
cosine(query_A, query_B)      0.9931
top-25 membership             22/25 identical
rank shift A->B               mean 2.14, max 7, 13/58 unmoved
plateau at the cut  A         rank25 0.86890 / rank26 0.86833   gap +0.00057
                    B         rank25 0.86842 / rank26 0.86789   gap +0.00052
```

The 3 listings the backend titles pull INTO the top 25 (`Senior Python Engineer | CAD, 3D
Geometry`, `Data Engineer - Machine Learning`, `Freelance Instructor GenAI`) displace 3 that are
better fits on their face (`AI Engineer (m/w/d) - Intelligente Suche`, `KI Entwickler`, `Senior
AI Platform Engineer`). So the finding is **real, and the direction is against intent** — the CAD
listing is exactly the classical-ML shape `deprioritise` then penalises.

But all six sit between cosine 0.866 and 0.874, in a plateau where adjacent ranks differ by
~0.0005. Which three survive the cut there is not a judgement the ranking is making.

**Disposition: `target_roles` unchanged, and the rank cut is the actual lever.** At `top_n: 30`
all six swapped listings are evaluated and the trade disappears entirely — without giving up the
backend-titled contract postings the titles were added to reach. Removing the titles would fix
the symptom by discarding the coverage.

**The `top_n` evidence, from the same run.** #88 observed the cut lands mid-plateau; this locates
where it should land instead. Largest gaps in the ranks 10–45 window:

```
after rank 43   +0.00519        after rank 30   +0.00382
after rank 10   +0.00471        after rank 40   +0.00298
after rank 13   +0.00412        after rank 25   +0.00057  <- where the cut is now
```

Rank 30 is a real break — **6.7x the gap the cut currently sits on** — and costs 5 more Haiku
calls. Rank 43 is the largest break in the window but evaluates 43 of 58 survivors, which is most
of the pool and stops being a rank cut in any meaningful sense. Filed separately: it is a
`config.py` change with no prompt-validation gate, and it should not ride a prompt PR.

**Caveat worth keeping.** `require_any_keyword` still gates the pool before ranking ever runs, so
backend-titled rows only reach the query if they also mention ML/AI/LLM. This measurement bounds
what the titles do to *ranking*; it says nothing about what they do to *reach*, which is a
hard-filter question and a different instrument.

## Fix — 2026-07-31 — re-copy the guard at upstream `9e9a4eef`

The second re-copy of the day. `gh-repo-baseline` #16 and #17 merged, moving the template
`ae78c6b3` → `9e9a4eef` and 1290 → 1499 lines. Same procedure as the last one (#81 § C),
which is now written down precisely because it is easy to get subtly wrong.

**Why now rather than later.** The previous entry said to wait for gh-repo-baseline#13 so
two re-copies would fold into one. That advice is void: **#13 was closed unmerged.** Not on
merit — it had gone `DIRTY` against the `_trigger_branches` rewrites in #14/#17, and redoing
it fresh buys a review round against the parser it will actually land on. With #11/#12/#13
closed and #14/#16/#17 merged, nothing was left pending, so there was nothing to wait for.

**What it resolves — verified against the copied file, not the PR titles.** One item, and
only one:

- `_job_contexts:matrix-refusal-one-indent` — **resolved.** All three things the item asked
  for. The refusal went from `re.match(r"^      matrix\s*:", line)` — one hardcoded indent —
  to `if indent == strategy and name == "matrix"`, a comparison against the indent the job's
  own keys sit at. Quoted `'matrix':` and the inline flow mapping `strategy: {matrix: ...}`
  are both handled, the latter by an explicit refusal rather than a parse.
- `_COMMENTED_EVENT:trailing-note-and-indent` (indent half) — **unchanged.** `_EVENT_KEY` and
  `_COMMENTED_EVENT` are byte-identical before and after; both still hardcode `^  `.
- `_trigger_branches:filter-name-any-depth` — **unchanged.** `^\s{3,}` byte-identical.

Those last two are **one upstream change, not two**. Both are gated on reading the event
indent off the keys under `on:` rather than assuming two spaces: a loose pattern moves
`current` onto `types:` under `pull_request:`, and the `branches:` below then filters
`types` instead — leaving the real event unfiltered, which passes. #13's closing comment
records the design, including that the filter-key pattern must derive its minimum indent
from that same level (`\s{event_indent+1,}`).

**That upstream change now exists, and an earlier revision of this paragraph said it did
not.** It read "and it does not exist yet ... Tracked upstream in gh-repo-baseline#10 ...
open and unticked". Both halves were false within hours of being committed: `18e71395`
("read the indent an `on:` block uses rather than assuming two") was authored thirteen
minutes after this pull request was opened and merged as gh-repo-baseline#23 at 17:59Z,
and gh-repo-baseline#10 closed as completed at 21:02Z the same day. Caught by the
`/pr-cycle` round-1 review of this PR. Note the failure mode is not the one this section
keeps recording: nothing here was inferred from a title or a docstring. The claim was
researched and true when written, and went stale before it merged — which no amount of
diffing the code at authoring time would have caught.

Checked in the template at `3471c855` rather than inferred from the commit title, per the
rule this section opens with: `_EVENT_KEY` and `_COMMENTED_EVENT` are gone as hardcoded-`^  `
constants, an `_event_indent()` helper measures the block instead, and the filter pattern is
built as `rf"^\s{{{indent + 1},}}..."` — the design #13 recorded. Whether it is *correct* is
deliberately not asserted here. That is the next re-copy's job, line by line against the
copied file.

**Both items still stand against this repo's copy**, which is at `9e9a4eef` and unaffected.
What changed is that the fix is available rather than pending, so the next re-copy is worth
doing rather than deferring — and it will not be a small one: five commits have touched the
template since `9e9a4eef`, and upstream `main` now carries it at 96,017 bytes against this
copy's 74,829.

**Six net-new tests**, all from the template, all about placing a job's keys by shape rather
than by column: `test_a_job_written_at_two_indents_is_refused`,
`test_a_matrix_is_refused_wherever_the_job_puts_it`, `test_a_name_is_read_wherever_the_job_puts_it`,
`test_a_step_key_called_matrix_is_not_a_matrix_job`, `test_a_strategy_written_inline_is_refused`,
`test_the_jobs_block_is_found_by_shape`. Like the last batch these are `tmp_path` unit tests
over synthetic workflows — they do not read this repo's `tests.yml`, and saying otherwise was
a deferred nit on #82 (#83).

Suite: 389 → 395. (Authored as 387 → 393 against the pre-#85 base; this branch was rebased
onto `main` after #85 and #88 landed, and #88's two `test_config.py` additions moved the
floor. The +6 is unchanged — it is the six tests listed above.)

## Fix #95 — 2026-08-03 — emit and verify the score arithmetic (Wave A keystone)

`EvaluationResult` gains `score_trace`, `SYSTEM_PROMPT` asks for it with a stable `rule_id` per
rule, and `check_score_trace` reconciles `start + Σdelta` against `match_score` in Python. The
row is never dropped for failing: it is logged at WARNING with the posting id, carries the
reasons in `ScoredJob.trace_warnings`, and renders them as an `**UNVERIFIED SCORE:**` line in
the digest.

**Placement is the load-bearing part.** `EvaluationResult.model_validate` sits inside
`_evaluate_one`'s bare `except Exception`, whose handler returns the job unevaluated — and
`format_digest` filters unevaluated rows out entirely. A check that raised in there would
delete the row it was meant to flag. It therefore runs in `evaluate_jobs`, after
`_evaluate_one` returns, on the surviving sample after re-evaluation. `check_score_trace` is
pure and non-raising so it needs no `try` of its own, and the placement is pinned by its
consequence — a test asserts a failing check still yields a digest row.

`score_trace` is optional on the model for the same reason: making it required would raise
inside that same `except`. An absent trace is reported by the checker, not by Pydantic.

**Rule ids are derived, not hand-written.** Each boost and penalty carries a `[rule_id]` tag at
the head of its bullet — at the *head* so every rule sentence still begins at its original
first word, since #95 must not reword or re-weight a rule (that is C1/C2/C3). `RULE_IDS` is
read back out of those tags by regex and interpolated into the trace spec, so a renamed rule
cannot leave the spec asking for the old id. The prompt is not decomposed into rule objects;
the issue put that out of scope and it was not needed.

### The measurement — one live freelancermap pool of 25, cached, same listings for every arm

```
                          parsed  trunc  arith-clean   mean   >=5   out-tok max
OLD (no trace, 512)       23/25     3        n/a       4.78    13    512 (capped)
trace-last, 1536          18/25     7      1/16 ( 6%)  5.44    13   1536 (capped)
trace-first, 2560         17/25     0     14/17 (82%)  4.12     8   2047
+total, +floor            24/25     0     22/24 (92%)  3.46     7   1666
SHIPPED (dup bullet gone) 25/25     0     22/25 (88%)  3.40     6   1294
```

The last row is the prompt as merged. The row above it is the same prompt carrying a
duplicated `score_trace` bullet, which `/simplify` found and removed — the field was
specified twice, and the stale copy sat *last* in a list relabelled "IN THIS ORDER",
handing the model two orderings for the one field whose position this whole result
turns on. Removing it took parseability to 25/25 and cut the output maximum by ~370
tokens. Re-measured rather than assumed: an unmeasured prompt edit is not finished.

**Three findings the issue did not anticipate, in the order they surfaced.**

1. **The token collision is total, not partial.** The issue predicted 512 "will re-open that
   failure mode". At 512 with the trace requested, **0 of 25 responses parsed** and all 25
   truncated at exactly the ceiling. 1536 did not clear it either. 2560 does: 24/25, zero
   truncation, max observed output 1666 tokens. That 24/25 is the same rate the pre-trace
   prompt achieved at 512, so the trace costs no parseability once the ceiling fits it.

2. **Asking for the trace *after* the score makes it decorative.** In the first arm the trace
   was the last field, so it was generated after `match_score` and could only rationalise it:
   **15 of 16 parseable traces failed the arithmetic, directionally** — the model scored above
   its own total, typically by +2 or +3. Field order is generation order. Moving `score_trace`
   to the first field, with the instruction to read the score off its total, took adherence
   from 1/16 to 14/17. This is what the handoff means by *forcing the arithmetic to be explicit
   rather than implicit*; asked for last, it forces nothing.

3. **The model wrote a `total` field whether or not it was asked, and wrote it as an
   expression.** Six of the trace-first failures were one identical `JSONDecodeError`. Dumping
   the raw response showed the cause: `"total": 6 + 1 + 1 - 2 - 1 - 3` — the addition worked
   out in the open, with nowhere to put the answer, and not valid JSON. Asking for `total` as
   one already-evaluated integer fixes those six, and buys a third check for free: a wrong
   `total` is the model failing at *addition*, while a correct `total` that `match_score`
   contradicts is the model *overriding a sum it had already worked out* — the D2/D3/D4 shape.
   Those were previously indistinguishable.

   One further failure was `match_score: 0`. Step 3 of the rubric states a cap and **no floor**,
   so a trace totalling 0 was emitted as 0 and `Field(ge=1)` rejected it, costing the row. The
   spec now names the floor, which makes explicit what `match_score: integer 1–10` already
   implied. No rule's magnitude changed.

**The check compares against a bounded total**, `clamp(start + Σdelta, 1, 9)`, not the bare sum
the issue wrote. A listing starting at 2 that takes the remote (−3) and ramp-up (−3) penalties
sums to −4 and `match_score` cannot go there — that is D6's shape exactly, so a raw-sum check
would flag correctly-scored rows on every run. Both bounds are the rubric's own (step 3's cap;
`Field(ge=1)`). The cap is unreachable by the rubric's maxima (6 + three 1-pt boosts = 9) and is
applied only because step 3 states it.

### Validation (CLAUDE.md's ≥5-listing gate — `tests/fixtures/scored_postings/` does not exist yet)

Run at 25 listings, as a controlled before/after: same cached pool, same ranking, same model,
only the prompt and `max_tokens` differing. Against the five §1 postings the handoff hand-scored:

```
posting   human  OLD  run1  run2    human band   OLD band    run1        run2
3004625     6.5    8     7     9    marginal     apply       apply       apply
3018325       4    7     5     5    hard_skip    apply       marginal    marginal
3025628       3    6     4     4    hard_skip    marginal    hard_skip   hard_skip
3028920       6    5     8     7    marginal     marginal    apply       apply
3003311     1.5    5     4     4    hard_skip    marginal    hard_skip   hard_skip

band accuracy   OLD 1/5   run1 2/5   run2 2/5
mean abs error  OLD 2.40  run1 1.20  run2 1.60
```

Band accuracy moves, which is the bar CLAUDE.md sets — *"a change that moves scores without
moving band accuracy is not an improvement"*. **D4 (#3028920) regressed**, 5 → 8/7 against a
human 6, and is recorded rather than averaged away.

**Two runs are shown because the second one revealed how noisy a single draw is, and that
caveat is load-bearing.** `run1` and `run2` are the same prompt over the same cached pool,
differing only by the duplicated-bullet removal: they **disagree on 8 of 24 listings, with a
maximum swing of 4 points**. So the direction is consistent — band accuracy 1/5 → 2/5 and MAE
down in both runs — but the *magnitude* (1.20 vs 1.60) is inside the sampling noise, and five
labelled postings cannot resolve it. Quoting a single MAE figure as if it were precise would
overstate what was measured.

That variance is a finding in its own right and a direct input to **A2/#96**: a fixture suite
asserting single-draw scores would flake badly at this spread. It is a second, independent
reason for the handoff's *"assert on band, not exact score"* — and it compounds with the
`reeval_below` max-of-two-draws interaction filed as #108.

**This is a real behavioural change, and no version of A1 was behaviour-neutral.** Trace-last
moved the pool mean *up* 4.78 → 5.44 while leaving the check firing on 94% of rows; the shipped
prompt moves it *down* to 3.40 with the check clean on 22 of 25. The distribution also
decompresses (`9x1 8x1 7x1 6x1 5x2 4x7 3x1 2x3 1x8` against a bunched `5x7 3x7`), which is D6 —
several hard blockers scoring the same as one soft mismatch — beginning to resolve. Fewer rows
clear `email_min_score: 5`: **6 of 25 against 13 of 23**. That is the rubric applied as written, and it is
the measurement C1/C2/C3 were waiting on; `email_min_score` is deliberately **not** touched here.

**The residual failure cleared.** The `+total, +floor` arm had one listing of 25 transposing
`fired` and `delta` (`"fired": -3`); on the shipped prompt all 25 parse. Recorded rather than
celebrated — one pool on one day, and the transposition is the kind of malformation that will
recur. It fails loudly and sorts last if it does, as parse failures already did; coercing it
would hide a real malformation.

**Discovered, filed separately, not fixed here:** `reeval_below: 4` re-evaluates anything below
4 and keeps the *higher* of two draws. With the arithmetic now applied faithfully, eight of 25
listings score 1 and twelve score below 4, so re-evaluation fires on roughly half the pool and systematically inflates
exactly the band the trace just corrected. `reeval_below` is explicitly out of #95's scope.

Suite: 395 → 424 (`/simplify` removed one test already owned by `test_models.py`).

---

## Feature #96 — 2026-08-03 — the A2 regression corpus, split manifest / local text

Wave A's second half. Nothing in the suite asserted anything about *scoring quality*
before this: `test_evaluation.py` mocks Haiku and checks plumbing, so all eight defects in
§ 1 of the scoring handoff were found by hand-reading a digest, twelve days after the first
one shipped.

**The corpus could not be built the way the issue describes it.** #96 asks for
`tests/fixtures/scored_postings/` holding "posting text, human score, and the specific rule
each case exercises". The text cannot be committed — this repo is public and linked from a
CV, and the postings are third-party copyrighted text naming real contact persons, which is
`data/jobscout.db`'s rule with one degree added. Split accordingly, by the maintainer's
call:

- `tests/fixtures/scored_postings.yaml` — **committed.** All fourteen § 6 cases: id, human
  score, band, the rule each exercises, the recorded tool score, and the issue that fixes
  it. No posting text.
- `tests/fixtures/scored_postings/` — **gitignored**, local only. Holds the minimal excerpt
  for each of the five cases marked `live_rescorable`, once the maintainer drops it in; on a
  fresh clone it does not exist and every live case skips saying so. A rule with no `!`
  exception, which is why the manifest sits *outside* the directory: a negation is one
  careless pattern away from whitelisting the text back in. `test_repo_invariants.py` gets a
  second tripwire, proven to fire by force-adding a probe file.

**The excerpting rule, corrected during the session.** The first version of the format
said to drop company names — wrong, and wrong in the way that leaves a fixture looking
healthy. `build_prompt` puts title, company and location in the request
(`prompt.py:126-128`), and for two cases the identity *is* the input under test: D4
(#3028920) fired the German penalty on language inferred from the company and the
location, which is the inference the rule carves out, and #3018325 turns on the client
being an öffentlicher Auftraggeber. Anonymise either and the case stops exercising its
rule while still passing. So: keep company and location unanonymised, strip named
individuals — the real privacy exposure, and nothing in the rubric reads them — and
excerpt to the *rule*, not to the score, without surrounding paragraphs added so the file
reads naturally. That last one is how an excerpt drifts back into a full posting. The
front-matter loader enforces the first half: title, company and location are required and
deliberately not defaulted, because a defaulted `company: unknown` would anonymise the
signal silently.

**The fidelity limit, recorded per fixture rather than as a footnote.** An excerpt-scored
fixture is not the conditions the human score was assigned under: the human read the whole
posting, the scorer sees a fragment — and the excerpting rule above widens that gap on
purpose. So a live result on an excerpt is evidence about *the rule* (did the clause fire,
in the stated direction) and not about *the score*; it does not support "the tool would now
score this posting correctly", and no rule should be tuned until an excerpt reproduces a
human number. Removing the limit would mean keeping the full text, which is the thing the
excerpting rule exists to prevent, so it is recorded rather than engineered away: a
`text_provenance` field per case (`excerpt` / `full` / `absent`), repeated in each excerpt's
front matter, checked against the manifest on load, and restated in the live assertion
message — which is what someone actually reads at the moment they decide what the number
means. The offline baseline is untouched by all of it: it asserts against a tool score
produced from the full posting in a real run, and never opens the text.

**The gitignore stands regardless of how little text a fixture carries.** Excerpting to the
rule reduces the exposure; it does not make third-party text something a public repo should
carry. Written into the `.gitignore` comment itself, where the argument for revisiting it
would be made.

**The offline mode asserts against the record, not against the model.** `band(recorded tool
score) == expected band` needs no network, no API key and no posting text, which is what
lets it run in CI at all. Live re-scoring (`JOBSCOUT_LIVE_EVAL=1`, one real call per case,
skips on missing text) is what *measures*; the offline mode records what was measured. Wave
C runs the first and updates the second.

**Eight failures, six of them band-visible.** #96 says "the eight current failures are
recorded as an expected baseline", and band-level assertions — which the same issue
mandates — see six. D1 (#3004625, tool 6 / human 6.5) and D4 (#3028920, tool 5 / human 6)
move the score by less than a band, so no band assertion can ever catch them. They are
recorded as `pass_with_known_defect` with the defect stated, and a test asserts that state
explicitly, so a green run cannot read as "all eight are covered" — #97 and #98 catch those
two against the `gaps` field and the trace instead.

**`baseline: fail` is a ratchet.** The six xfail *strictly*, so a Wave C fix turns the XPASS
red until someone re-records the score and flips the flag. A silent improvement and a silent
regression are equally impossible. Verified by temporarily editing #3003311's recorded score
into its band: both the strict XPASS and the explicit `test_every_baseline_failure_really_
does_miss_its_band` fired, each naming the row.

**`reeval_below` is pinned to 0**, per § 9's unlisted constraint: production re-evaluates
anything below 4 and keeps the higher of two draws, and six of the eight cases target
`hard_skip`, which sits inside that range. Unpinned they are scored by max-of-two and the
band assertions flake on the second draw. Pinned twice — as a constant, and behaviourally
against the real `evaluate_jobs` with a mocked client, because asserting the constant only
proves the constant.

**One discrepancy recorded rather than reconciled.** `digests/2026-07-23.md` scores
#3025628 at 5/10 where § 6 says 6. The manifest transcribes § 6 and notes the disagreement;
both are `marginal`, so the baseline verdict is identical either way, and max-of-two is one
candidate explanation. Same treatment for the digest scores that exist for two of the six
`unrecorded` controls — leads for the next re-recording, deliberately not adopted, since
nothing establishes the human score was assigned to that run's posting.

**Not done, and why.** Nine of the fourteen have no local posting text, so they are
metadata-only and cannot be live re-scored. Synthesising text was considered and rejected:
it severs the human score from what it was assigned to, and a synthetic fixture that passes
tells you nothing. #3030519 — a fifteenth case the maintainer is supplying, covering D6,
which the § 6 set has no dedicated case for — is not in the manifest yet; it needs a human
score and a band, and is then one row.

Suite: 395 → 423 collected — 16 passed, 6 xfailed and 5 skipped from the new module, plus
one new invariant. The five skips are the live cases, which never run in CI.

---

## Feature #96 — 2026-08-03 — the brief's corrections, and five fixtures land

`docs/issue_96_agent_brief.md` (untracked, maintainer-supplied) settled the manifest
corrections and delivered posting text for five of the fourteen cases. Applied as written;
four claims verified against the repo first, per the brief's own standing constraint.

**#3030519 was never in the manifest**, so there was nothing to remove — it entered this
session as a sixth text candidate and was already excluded from the corpus for the reason
the brief gives independently: not a § 6 case, and it never reached the evaluator
(published 31.07 15:40, inside the ingestion window, dropped before scoring), so no correct
`tool_score` exists for it. The manifest now records *why* it is absent, with the human 3.5
/ `hard_skip` reference for **#107**, so it does not get re-added by the next reader.

**The two same-band cases are xfailed non-strictly.** #3004625 (6 / 6.5) and #3028920
(5 / 6) both land tool and human in `marginal`, so the band assertion passes today and
would pass with D1 and D4 unfixed — D1 is a defect in the *contents* of `gaps`, D4 in the
*provenance label* on a language penalty, and neither moves magnitude. Both carry
`reason="band assertion cannot detect this defect; needs score_trace (#95)"` verbatim, as a
shared constant so it stays greppable. They report **XPASS**, which is the honest signal:
the assertion runs, passes, and decides nothing. `xfail_strict` is unset in
`pyproject.toml`, checked, so XPASS does not fail the suite — which is the intended
behaviour here and the opposite of the strict ratchet on the six real failures.

**#3028920 is `provenance: full`, not `excerpt`** — the one case where excerpting is not
merely lossy but invalidating. D4 fires on an *absence*: German inferred from location,
relabelled "declared", penalised on a posting that declares no German requirement. A scorer
handed two paragraphs finds no declared requirement *because* it was handed two paragraphs,
so an excerpt would manufacture the pass. The row stays, the fixture body is absent, and
the live test skips until the full text lands. The recovered prose in the brief was
deliberately not committed as the fixture, as instructed.

**Three findings from verification, none of which refute the brief:**

- **The card-vs-body divergence cannot be reproduced inside the evaluator, and this is not
  a gap in the fixture.** `build_prompt` (`prompt.py:126-129`) sends title, company,
  location and description — no percentage. The model has never seen the card. #3025628's
  front matter carries `remote_percentage: 100` so the row records the card state, but the
  divergence is real at the *filter* (which passed the row on a metadata field that was
  true) and invisible at the *evaluator*, which sees prose alone. That is precisely why § 9
  calls the −3 prose rule the sole detector for the class.
- **`20 % Auslastung` cannot reach the fixture at all.** `JobListing` has no workload field
  — not in the model, not in the adapter, not in the prompt. Testing the Wave D
  `Auslastung` dimension is a `JobListing` change and belongs to its own issue, not to
  #2999393's row. Filed as **#110** (`discovered`, `size-s`), scoped to expressibility and
  explicitly not to scoring: whether low `Auslastung` should move a score is a Wave D
  question and Wave D is unscoped. Its first task is a verification that may refute it —
  the trimmed search-payload fixture carries no such key on any row, and
  `projectContractType` holds only `{type, remoteInPercent}`, so the value may live on the
  project detail page rather than in the search payload. Confirm against a live payload
  before writing code.
- **Two fixtures have reconstructed titles.** #3018325 and #2999393 came without a
  headline, and the title reaches the model. Both files carry a `title_provenance` line
  saying so; #3025628's title is verbatim from `digests/2026-07-23.md` and #3004625's is
  the first line of the supplied excerpt.

**Coverage is marked partial in the manifest**, with the outstanding items and who holds
each, so a green suite cannot read as full coverage. The **C3 sufficiency gate** went onto
#96's acceptance criteria rather than staying a side note: every case in the corpus is an
over-scoring failure or a same-band defect, so at least two `apply`-band positive controls
must be *scorable* before C3's rebalancing is validated against it — three such rows exist
and none has text or a recorded score, so the usable count is zero today.

`REEVAL_BELOW=0` is now documented for pipeline comparison runs in dev-notes, not just
pinned in the harness — the max-of-two draw inflates the bottom of the distribution, which
is exactly where the `hard_skip` rows a before/after run is watching live.

Suite: 425 collected — 412 passed, 6 xfailed, 2 xpassed, 5 skipped. The four excerpt files
load and parse (verified against the loader directly, since a live run needs a key); the
fifth skips pending text.

(Both counts above were taken against the pre-#95 base. This branch merged `main` after #95
landed; the merged floor is **460 collected — 447 passed, 6 xfailed, 2 xpassed, 5 skipped**.
The 425 was also the tally at this entry, and three later commits on the branch added tests
after it. The 6 xfailed and 2 xpassed are unchanged, which is the number that matters here —
see the module's `BAND_BLIND_REASON`, whose issue pointer moved from #95 to #97/#98 in the
same merge, `score_trace` now being built rather than pending.)

---

## Chore — 2026-08-03 — gitignore the agent briefs

`docs/issue_96_agent_brief.md` is untracked but sits in `docs/`, carrying verbatim excerpts
from five postings plus the recovered Bosch prose. One `git add docs/` publishes it, which
is a likelier accident than the database — that at least lives behind its own ignore rule
in a directory nobody stages by hand.

Ignored as a glob, `docs/*_agent_brief.md`, not as one filename: the exposure recurs with
every brief, and the next one should not depend on somebody remembering this line. Third
tripwire in `test_repo_invariants.py`, which is why that module was written as a category
rather than as one special case — verified by force-adding a probe brief and watching it
fail, then unstaging.

The rule lands on `main` when this branch merges. Until then the file is untracked in the
main checkout and unprotected there, so do not stage `docs/` wholesale before the merge.

---

## Docs #164 — 2026-12-28 — `CLAUDE.md` becomes rules and pointers

`CLAUDE.md` mixed rules with history and with status claims that went stale silently. It now
states no status, only the command that checks it. What was removed is quoted below verbatim, as
it stood at `f6341d8`.

⚠️ **The quotes are history, not instruction.** Several were already false when moved: the
schedule they call live was retired by #162, `Run tests` no longer has a schedule gate, and #3
and #26–#29 are closed. Live rules are in `CLAUDE.md`; live state comes from `gh` and `git`.

### Validation for scoring changes

> Validation for scoring changes:
> - ✅ The manifest `tests/fixtures/scored_postings.yaml` **already exists** — landed
>   2026-08-03 by #96, PR #111. Run
>   `git ls-files tests/fixtures/scored_postings.yaml` before concluding otherwise.
> - **`pytest tests/test_scored_postings.py` on its own does not measure a
>   calibration change.** Offline is the default mode: it asserts the *recorded*
>   tool scores and never calls the model, so it cannot see a `SYSTEM_PROMPT` or
>   `profile.yaml` edit at all. Measuring one needs `JOBSCOUT_LIVE_EVAL=1`, which
>   in turn needs `ANTHROPIC_API_KEY` and the gitignored posting text. A green
>   offline run is not validation of a prompt change.
> - Comment the band accuracy before and after on the issue. The suite reports
>   xfail/xpass counts rather than a percentage, and six of the eight known
>   defects are band-visible — derive the number from those. **A change that moves
>   scores without moving band accuracy is not an improvement.**
> - **Key this on the manifest, not on `tests/fixtures/scored_postings/`.**
>   That directory holds the posting excerpts, is gitignored by design, and
>   exists only on the maintainer's machine — a gate keyed to it would never
>   fire in CI, in a fresh clone, or for a cloud agent, which is every case
>   the gate exists for.
> - The fixture set **now supersedes** the ≥5-listing validation gate below for
>   any change to `SYSTEM_PROMPT`, `profile.yaml`, or the filter predicates.
>   (This section previously stated both as conditionals — "If
>   `tests/fixtures/scored_postings.yaml` exists, run" and "Until the manifest
>   exists, the ≥5-listing validation gate below applies" — which was true when
>   written and has since gone stale.)

### `jobscout.db` and the draft convention — why (#111, #117)

> **`data/jobscout.db` is never committed** — it holds the full description of every ingested
> listing, and republishing ingested source content is not ours to do. It is gitignored, lives
> only on disk locally, and survives between CI runs via an Actions cache.
> `tests/test_repo_invariants.py` fails if it becomes tracked again.
> **A PR with an open maintainer decision on its contents stays in draft.** Mark it
> `needs-maintainer-decision` so the reason is visible and queryable
> (`is:pr label:needs-maintainer-decision`), and keep it a draft until the decision closes —
> GitHub refuses to merge a draft, so the block is native and needs no workflow or ruleset.
> The label alone does not block, and draft alone does not say why; both together cost one
> habit. This exists because #111 merged while the decision about what its manifest should
> carry was still open and being actively worked (#117), and nothing objected: CI was green
> and correct, review had happened, and the decision was open *downstream* of review, which
> is the state no check models.

### Rubric PRs one at a time — why (#111, #100, #97 × #98)

> **Rubric-touching PRs merge ONE AT A TIME, and two must never sit ready simultaneously.**
> A PR that edits `SYSTEM_PROMPT` or `profile.yaml` changes what the model is shown, which
> invalidates every `live_baseline` measured against the old input — so two such PRs in
> flight together mean whichever merges second must re-record before it can merge. That cost
> is inherent and not a defect: two branches touching the rubric cannot both be measured in
> advance. Sequencing is the part that is avoidable. Before marking a rubric-touching PR
> ready, check whether another already is; if so, let it land first and rebase behind it.
> There is no label for this — the check is over the files a PR touches, which cannot go
> stale the way a label can:
>
> ```bash
> gh pr list --state open --json number,title,files \
>   --jq '.[] | select(any(.files[].path; test("evaluation/prompt\\.py|^profile\\.yaml$"))) | "\(.number) \(.title)"'
> ```
>
> This is a *different* failure from the draft convention above, and that convention does not
> catch it — the merge is legitimate and simply moves an input, with no open decision anywhere.
> It has now happened three times: #111, then #100 (both discovered after the fact), then
> #97 × #98 on 2026-08-04, which `test_live_baselines_are_not_stale` caught **before** the
> merge rather than after. The guard closes the detection half permanently; this rule is about
> not paying the re-record in the first place. Full record in the header of
> `tests/fixtures/scored_postings.yaml` under "THIRD OCCURRENCE".

### The `main`-only rule and the pivot

> **Never push to `main` directly, force-push, or merge into `main` by hand.** All work reaches `main`
> through a branch and a reviewed PR — a hotfix is a short-lived branch and a fast PR, not an edit on
> `main`. (This replaces the previous stash → checkout main → edit → push hotfix flow.)
>
> ✅ **The FTE → freelance pivot is complete** (specs #26–#29; integration branch merged 2026-07-23)
> — this paragraph is history, not instruction. It ran on a long-lived integration branch,
> `v2-freelance-pivot`, cut from `main`, with one branch per spec (`spec-1-contract-model`,
> `spec-2-profile-filter`, `spec-3-freelancermap-adapter`, `spec-4-e5-ranking-eval`) PR'd into it, so
> `main` could hold the last working pipeline while the pipeline was deliberately dark from spec 1
> until spec 3 re-armed it. That branch merged in PR #42 and no longer exists on `origin`; `v2.0.0`
> marks the merge point, and the daily run has been live since 2026-07-31. **Branch from `main` and
> PR into `main`, per the rule above.** (This section previously stated the arrangement in the
> imperative present — "PRs *into* the integration branch, never into `main`" — which was true when
> written and has since gone stale. An agent following it would push against a base that cannot be
> resolved, and it sat directly below the `main`-only rule it contradicted. Same failure mode the tag
> paragraphs below already warn about.)

### Tags

> **Tags are semver.** ✅ **`v1.0.0` already exists** — annotated, pushed, at `af51f15` on `main`,
> tagged 2026-07-20. It marks the FTE-era pipeline so it stays recoverable by name, and it
> established the scheme. **Do not re-create or move it**; run `git tag -l` before concluding
> otherwise. (This paragraph previously read "the repo has no tags today", which was true when
> written and has since misled at least one session into reporting the tag as missing.)
>
> ✅ **`v2.0.0` already exists** — annotated, pushed, at `526c007` on `main` (the PR #42 merge that
> landed the integration branch), tagged 2026-07-23. It marks the pivot complete: the integration
> branch had merged and spec 4's ≥5-listing validation had passed at the point it was cut.
> **Do not re-create or move it**; run `git tag -l` before concluding otherwise. Fixes landed on
> `main` after this tag (e.g. #44, #45) are unreleased under any tag — that's expected, not a defect;
> cut a new tag (`v2.0.1`/`v2.1.0`) only when there's a reason to mark a release point. (This
> paragraph previously read "still to do: tag v2.0.0 ...", which was true when written and has since
> gone stale — same failure mode the `v1.0.0` paragraph above already warns about.)

### Automatic PR review

> **Automatic PR review is disarmed** (2026-07-23) — the `review:` job in `.github/workflows/claude.yml`
> is gated `if: false` after repeated unexplained failures. `@claude <request>` on a PR still reviews on
> demand; re-arm by restoring that job's `if:` condition.

### The daily run, and a workflow's two switches

> ✅ **The daily run is live** (since 2026-07-31) — `daily_run.yml` fires at `15 3 * * *` and emails the
> digest. **A workflow has two independent switches, and only one is in the repo.** The YAML's
> `schedule:` block was armed by spec 3 in `391aab4`, but the workflow *object* stayed
> `disabled_manually` at the GitHub level from spec 1's dark period until it was enabled by hand on
> 2026-07-31 — so for 19 days the file, `git log` and green CI all read healthy while nothing ran.
> **Never conclude the schedule is live from the YAML alone**; `gh workflow list --all` is the only
> place that state is visible. Verified end to end by dispatch run `30656471332`: 75 ingested → 22 past
> the hard filter → 8 emailed. Note `Run tests` is gated `if: github.event_name != 'schedule'`, so
> scheduled runs execute the pipeline with no test gate — use `gh workflow run daily_run.yml` when you
> want `pytest` to run first.

### Session state

> ## Session State
>
> Before starting work, read the **[Wayfinder map (issue #3)](https://github.com/marcosfsousa/agentic-job-hunter/issues/3)**
> for where we left off — its "Decisions so far" section is the running record, and the four hand-off
> specs (#26 → #27 → #28 → #29, each blocking the next) are the work queue. Open work generally lives
> in GitHub issues via `gh` → `docs/agents/issue-tracker.md`.
>
> `docs/session-state.md` is **closed** (2026-07-22) and is not maintained. It is kept only as a
> historical record of the FTE-era pipeline; do not read it for current state or update it.
