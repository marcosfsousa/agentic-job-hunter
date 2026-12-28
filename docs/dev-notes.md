# JobScout — Developer Reference

## Session State Template

# Session State

**Last updated:** YYYY-MM-DD

## Status
- Completed through: [stage name]
- Last working command: `[command]`

## Known issues
- [issue and fix, one line each]

## Next session
- [ ] Task 1
- [ ] Task 2
- [ ] Task 3

## Spec reference
[Link to relevant section of SPECS.md if applicable]

## How to run
```bash
conda activate jobscout
python -m jobscout.run           # Full pipeline
python -m jobscout.run --dry-run # Fetch + filter + rank, skip delivery
python -m pytest tests/          # Run tests
```

`pytest` sets `pythonpath = ["src"]` (pyproject.toml), resolved against the rootdir of
whichever tree it was started from. Two consequences: the suite runs on a fresh clone with
no `pip install -e .`, and a run started from a `.claude/worktrees/<name>/` checkout tests
*that* worktree's source instead of silently importing the main checkout's via the editable
`.pth`. `tests/test_repo_invariants.py::test_suite_imports_src_from_this_tree` fails loudly
if that ever stops holding. Note this covers pytest only — a bare `python -m jobscout.run`
or a REPL started inside a worktree still resolves to the main checkout.

## Environment
- API keys in `.env` (loaded via python-dotenv, gitignored)

**A worktree inherits the main checkout's `.env`** — nothing to copy, nothing to export.
`.env` is gitignored (it holds the key), and gitignored untracked files do not follow a
`git worktree`, so a worktree used to start with no key at all. `config.load_env()` now
resolves the main checkout's copy through `git rev-parse --git-common-dir` as well as the
worktree's own (#146). Precedence is shell env var → the worktree's `.env` → the main
checkout's, so a deliberate local override still wins and CI's repository secrets are
never overridden by a file.
- Conda environment: `jobscout` (Python 3.11)
- No Docker needed for development

Required keys:
- `ANTHROPIC_API_KEY` — LLM evaluation (Claude Haiku)

Optional: `RESEND_API_KEY` + `EMAIL_FROM` + `EMAIL_TO` — email delivery, skipped if unset.

The Adzuna and Open Web Ninja keys are gone with their adapters. **No source key is required
at all**: the one registered adapter, freelancermap, ingests anonymously — and must, since
never authenticating is one of the binding constraints under which ingesting it was accepted
(issue #11). Do not add a freelancermap credential.

Operational overrides, all optional and all with sane defaults in `config.py`:
- `FREELANCERMAP_MIN_RAW_INGEST` (default 30) — distinct-project floor below which the run
  fails loudly rather than delivering an empty digest. Must stay above 22; see `config.py`.
- `FEEDBACK_WEIGHT`, `REEVAL_BELOW` — ranking and evaluation tuning. (The old
  `EMBEDDING_MIN_SCORE` cosine floor was removed in spec 4: it was scale-coupled and went
  stale on the e5 swap. The LLM pool is bounded by the `top_n` rank cut instead.)

`freelancermap_max_requests` (default 10) is **not** in that list on purpose. It is the hard
request cap — one of issue #11's binding constraints — and a ceiling an operator can raise from
the environment is a convention, which is the thing a cap exists instead of. Changing it is a
code change and a review.

## Key files
- `profile.yaml` — User profile (skills, preferences, dealbreakers)
- `src/jobscout/models.py` — Core data models (`JobListing`, `EvaluationResult`)
- `src/jobscout/adapters/base.py` — Abstract adapter interface all adapters must follow
- `src/jobscout/run.py` — Main pipeline orchestrator
- `src/jobscout/config.py` — Config loading and validation

## Ops checks

### Sync local with remote before working
```bash
git fetch origin && git status
git pull  # data/jobscout.db is untracked — a pull never touches it
```

### Check what the daily pipeline did
```bash
# Job counts by day
sqlite3 data/jobscout.db "SELECT date(first_seen) as day, COUNT(*) FROM seen_jobs GROUP BY day ORDER BY day DESC LIMIT 7;"
sqlite3 data/jobscout.db "SELECT digest_date, COUNT(*) FROM digest_jobs GROUP BY digest_date ORDER BY digest_date DESC LIMIT 7;"

# Latest run status and logs
gh run list --limit 5 --workflow=daily_run.yml
gh run view <RUN_ID> --log | awk -F'\t' '$2=="Run pipeline" {print $3}' | grep "jobscout\."
```

### Check whether a workflow actually runs
```bash
gh workflow list --all                              # the workflow object: active or disabled
grep -n -A6 '^on:' .github/workflows/daily_run.yml  # the triggers in the file
gh workflow run daily_run.yml                       # run the pipeline by hand
```

These are two independent switches and only the second is in the repo. A workflow can read as armed
in the YAML, with green CI, while its object is disabled on GitHub. That once hid 19 days of
missed runs (`docs/build-log.md`, "Ops — 2026-07-31").

### Automatic PR review
```bash
grep -n -A5 '^  review:' .github/workflows/claude.yml  # `if: false` means disarmed
```

To re-arm it, restore the `review:` job's `if:` condition; the original is in the comment on that
job. `@claude <request>` on a PR asks for a review on demand either way.

### Re-score the hand-scored corpus (#96)

This is the runbook for the validation gate in `CLAUDE.md`.

`pytest` alone runs the corpus **offline**, from the recorded tool scores in
`tests/fixtures/scored_postings.yaml` — no network, no API key. That is the mode CI runs,
and the mode that reports the six recorded baseline failures as `xfailed`.

Live re-scoring calls Haiku once per posting and is opt-in:

```bash
JOBSCOUT_LIVE_EVAL=1 pytest tests/test_scored_postings.py -rs   # needs ANTHROPIC_API_KEY
```

The key does not have to be exported for that run — the harness loads `.env` itself, from
the main checkout if this is a worktree, before it decides whether to skip. The two
preconditions skip separately and say so: no key names `.env` as the remedy, missing
posting text names `JOBSCOUT_FIXTURE_DIR`.

**In a worktree or a fresh clone, set `JOBSCOUT_FIXTURE_DIR`.** The posting bodies are
gitignored, and gitignored files do not follow a `git worktree`, so the default path
resolves into a checkout that has no copy of them. Point the variable at one copy held
outside any checkout and every checkout reads it (#122):

```bash
JOBSCOUT_FIXTURE_DIR=~/jobscout-fixtures JOBSCOUT_LIVE_EVAL=1 pytest tests/test_scored_postings.py -rs
```

Put it in the main checkout's `.env` to set it once for every worktree — that is the same
`.env` the key lives in, and the harness resolves it from the git common dir either way
(#146). Unset, the path is exactly what it was before, so CI is unaffected. An override
pointing at a directory that does not exist skips and says so rather than falling back
silently, because a silent fallback is indistinguishable from the fix not working.

**With the key but no posting text, that run is not free.** Every corpus case skips, but
`test_conjunction_still_fires_the_german_penalty` is synthetic — its listing is written in
the test file — so it needs no bodies and spends one real API call. That is the whole live
result a fresh clone or a worktree can produce, and it is why the case is not gated behind
a fixture directory it never reads.

Set `REEVAL_BELOW=0` on any baseline or comparison run of the **pipeline** too —
`REEVAL_BELOW=0 python -m jobscout.run` — not just in the harness, which pins it already.
Unpinned, the max-of-two draw issues a second evaluation for anything under 4 and keeps the
higher, which inflates the bottom of the distribution and confounds exactly the `hard_skip`
rows a before/after comparison is looking at.

It skips any case whose posting text is missing. That text is **gitignored** —
`tests/fixtures/scored_postings/<id>.md`, third-party posting content that does not go in
a public repo, guarded by `tests/test_repo_invariants.py`. On a fresh clone with no
`JOBSCOUT_FIXTURE_DIR` set, the directory does not exist and every case reading it skips
with that reason — every case but the synthetic control above, which reads nothing and
still runs. The format for re-creating the text is in the manifest's header comment.

**Using it as the gate.** Run it before and after a change to `SYSTEM_PROMPT`, `profile.yaml` or
the filter predicates, and comment both results on the issue.

- **Read the skips first.** The run exits green when every corpus case skipped, and a skipped case
  is not evidence. `-rs` prints each one with its reason.
- **What a live run reports.** Cases with `text_provenance: excerpt` are compared on which rules
  fired; only `full` cases are judged on their band. Most known defects are band-visible offline
  only, so do not derive a live band accuracy from the offline `xfailed` count. If no `full` case
  ran, say so and report the fired rules alone.
- **After a rubric edit the excerpt comparison skips**, because `live_baseline` describes the old
  prompt, and the offline `test_live_baselines_are_not_stale` fails. Re-measure `live_baseline` as
  the manifest header describes; its old and new `fired` counts are the before and after. Never
  edit a fingerprint to match.
- **The harness never runs the hard filter**: it hands listings straight to `evaluate_jobs`. For a
  predicate change its result says nothing about the predicate; `tests/test_filter.py` covers that.
- **Without the key or the posting text**, write "not validated" in the PR and leave it in draft
  for someone who has both.

The ≥5-listing check cited in older build-log entries is superseded by this gate, and a live run
does not satisfy it: too few cases are live, and most of those are excerpts.

**Read a live result as evidence about the rule, not about the score.** An excerpt holds only the
clauses the rule reads, and the human scored the whole
posting, so the two are not the same conditions. Watch whether the clause fires and in
which direction; do not tune a rule until an excerpt reproduces a human number. Each case
records its `text_provenance` and the excerpt repeats it in front matter, so a full posting
behind a case declared `excerpt` fails rather than quietly upgrading the claim. The offline
baseline is unaffected — it never reads the text.

### Check GH Actions queue delay trend
```bash
gh run list --limit 10 --workflow=daily_run.yml --json startedAt,createdAt | python scripts/check_run_delays.py
```

## Future extensions (not in scope for MVP)
Do not build these during the initial sprint:
- Feedback loop (thumbs-up/down data to adjust scoring weights)
- Additional markets (Portugal, Netherlands, remote-global)
- Company research agent
- Application tracker / CRM
- Skill gap dashboard
- LangGraph orchestration
