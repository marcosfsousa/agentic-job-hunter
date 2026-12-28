# CLAUDE.md — JobScout

Rules and pointers only. State that can change (workflows, tags, branches, the queue) is never
written here; run the command given instead.

## Overview

Personal AI job matching pipeline: a digest by email plus a markdown archive.
Goal: fewer, higher-quality matches. This tool finds and ranks. User decides what to apply to.

## Architecture

`Ingest → Hard Filter → Embed + Rank → LLM Evaluate → Deliver`

- Each stage is a separate module under `src/jobscout/`
- Adapters in `adapters/` are pluggable — new market = new adapter file (follow `adapters/base.py` exactly) + an `_ADAPTER_REGISTRY` entry in `run.py`; pipeline stages never change
- `profile.yaml` is the single source of truth for all user preferences. No hardcoded filters anywhere.
- SQLite at `data/jobscout.db` for deduplication and feedback. No external DBs.
- In-memory numpy cosine similarity for ranking — no vector store needed at this scale.

## Code conventions

- Python 3.11+, type hints everywhere, dataclasses for data structures
- Pydantic for external API validation; `httpx` (async) for all HTTP; `pathlib.Path` not `os.path`
- All config via `config.py` — never hardcode paths or keys
- `logging` stdlib only, no `print()`
- Tests in `tests/` with pytest; API fixtures in `tests/fixtures/`. Run `pytest` after any change to models, filters, or ranking

## Constraints

- **NEVER auto-apply to jobs.**
- Use Claude Haiku for evaluation (not Sonnet); local `intfloat/multilingual-e5-small` for embeddings (asymmetric: profile query vs job document, via e5's `query:` / `passage:` prefixes).
- LLM evaluation runs on top 20–30 jobs only, after hard filter and ranking reduce the pool.
- Hard filter is deterministic and cheap — no LLM calls, ever.
- Pipeline must be idempotent — same day = same digest.
- **`data/jobscout.db` is never committed** — it holds full listing text that is not ours to republish.
- **The private evaluation log stays out of the repo.** A finding from it becomes an issue only as a reproducible behaviour with a posting ID. Quote a specific note inline in an issue if its reasoning is unclear; never commit the file or paraphrase it at length in a committed document.

## Working a tracked issue

"Work #<n>" means fetch the issue and follow it; no further briefing needed. First read the issue
and the section of `docs/jobscout_scoring_handoff.md` it links (incl. § 9 verification results).

- **If implementing reveals the diagnosis was wrong: STOP.** Comment on the issue with what the code actually does, and report back. Do not implement an adjacent fix you think is better.
- Stay inside the issue's `Scope: In`. Anything wrong outside it becomes a new issue labelled `discovered`, not a fix in passing.
- `Acceptance criteria` bound the work. Nothing beyond them ships.
- When all todos for the session are done, prompt the user: "All todos complete — run `/simplify` on files modified this session before closing?"

**Validation gate** for any change to `SYSTEM_PROMPT`, `profile.yaml` or the filter predicates:

- Run the corpus live, before and after: `JOBSCOUT_LIVE_EVAL=1 pytest tests/test_scored_postings.py -rs`. Runbook, including re-measuring `live_baseline` after a rubric edit: `docs/dev-notes.md#re-score-the-hand-scored-corpus-96`.
- **An offline pass is not validation** — it asserts recorded scores and never calls the model. Neither is a live pass whose cases skipped; `-rs` lists them.
- Comment before and after on the issue: which rules fired, and band accuracy for any full-posting row that ran. Most known defects are band-visible offline only, so the offline xfail count is not a live result. **A change that moves scores without moving band accuracy is not an improvement.**
- No key or posting text? Say "not validated" in the PR and leave it in draft.
- Key the gate on the manifest `tests/fixtures/scored_postings.yaml`, not the gitignored `tests/fixtures/scored_postings/`, which is absent from CI and fresh clones.

## Git workflow

- Always run `git pull` before making any file changes — the pipeline workflow commits `data/feedback.yaml`.
- **Never push to `main` directly, force-push, or merge into `main` by hand.** Branch from `main`, PR into `main`, reviewed — hotfixes included.
- **A PR with an open maintainer decision on its contents stays in draft**, labelled `needs-maintainer-decision` until it closes. Draft blocks the merge; the label says why.
- **Rubric-touching PRs merge ONE AT A TIME, and two must never sit ready simultaneously** — each edit to `SYSTEM_PROMPT` or `profile.yaml` invalidates every `live_baseline`. Before marking one ready, run this; if another is ready, let it land and rebase behind it:

  ```bash
  gh pr list --state open --json number,title,files \
    --jq '.[] | select(any(.files[].path; test("evaluation/prompt\\.py|^profile\\.yaml$"))) | "\(.number) \(.title)"'
  ```

- Tags are semver. Never re-create or move an existing tag (`git tag -l`); cut a new one only to mark a release point.
- Never infer from the YAML that a workflow runs: `gh workflow list --all` shows whether it is enabled.

## Pointers

- Where we left off, read before starting: #105. If it is closed: `gh issue list --label wayfinder:map --state open`
- Issue tracker (GitHub issues, `gh` CLI): `docs/agents/issue-tracker.md` · triage labels, used verbatim: `docs/agents/triage-labels.md`
- Domain docs: `CONTEXT.md` and `docs/adr/`, used as `docs/agents/domain.md` describes
- Setup and run: `docs/dev-notes.md` · sync, pipeline, workflow and auto-review checks: `docs/dev-notes.md#ops-checks`
- Build history: `docs/build-log.md`. `docs/session-state.md` is a closed FTE-era record; do not read it for current state or update it.
