# dev-activity-warehouse

A dbt + DuckDB analytics-engineering project built on **real, public GitHub
event data** ([GH Archive](https://www.gharchive.org/)). GitHub activity stands
in for the product usage events of a developer-tools product. The project
takes a raw, messy, append-only event feed and turns it into tested, documented
dimensional models and a single, reconciled company metric, then puts a
**grounded natural-language layer** on top so a non-technical stakeholder can
ask questions without being able to get an invented number back.

It runs locally, with no accounts, API keys or paid services. An LLM is
optional: by default the assistant uses a deterministic router.

---

## What it demonstrates

| Analytics engineering concern | Where it lives |
|---|---|
| **Source contracts**: upstream records checked before landing; failures quarantined with reasons, never silently dropped | `contracts/github_events.yml`, `ingest/load_gharchive.py`, `raw.github_events_quarantine` |
| **Dimensional modeling** with a stated grain for every model | `models/marts/core/`: 4 dimensions, 5 facts (transaction, accumulating snapshot, Type 2 history, two aggregates) |
| **Append-only history / CDC**: a Type 2 pull-request state history rebuilt by replaying the event log | `int_pull_request_state_changes` → `fct_pull_request_state_history` |
| **Reconciling competing metric definitions** into one canonical, reusable definition | `macros/active_developer_definitions.sql`, `metrics_active_developers_daily`, `rpt_active_developer_reconciliation` |
| **Tests** for uniqueness, completeness, relationships, business rules and edge cases | 95 dbt data tests, 5 dbt unit tests, 65 pytest tests |
| **Enforced model contracts** (column names, types, `not_null` / `primary_key` constraints) | 13 models under `marts/` |
| **Freshness, completeness, volume and contract monitoring** | `dbt source freshness`, `dim_hours`, `assert_*` tests, `rpt_pipeline_health` |
| **Incremental processing**, idempotent on reload | `fct_events` (delete+insert on `event_id`, `_loaded_at` watermark) |
| **Documentation and lineage** | `dbt docs generate` / `dbt docs serve`; `models/docs.md` |
| **Handling upstream schema drift** | `stg_github__pull_request_events` (old `closed`+`merged=true` vs current `action=merged`) |
| **AI-infrastructure data**: how much code review comes from AI agents | `metrics_review_activity_daily`, `seeds/ai_agent_accounts.csv` |
| **Grounded LLM layer / self-serve**: plain-English questions answered only from governed metrics, with refusals instead of guesses | `assistant/` (CLI + web page), `tests/test_assistant_grounding.py` |

---

## Architecture

```
  data.gharchive.org  (hourly .json.gz, public, no auth)
          │
          ▼
  ingest/load_gharchive.py ─── contracts/github_events.yml
    • parallel cached download        • required fields + types
    • 404 → "missing_upstream"        • rules (id format, hour bounds, ...)
          │
          ▼
  raw (DuckDB) ─ github_events (append-only) ─ github_events_quarantine ─ load_manifest
          │
          ▼  dbt
  staging        stg_github__events (dedupe, typing)  stg_github__pull_request_events (drift)
          │
  intermediate   int_actors__classified   int_pull_request_state_changes
          │
  marts/core     dim_actors  dim_repos  dim_event_types  dim_hours
                 fct_events (incremental)  fct_pull_requests  fct_pull_request_state_history
                 fct_actor_hourly_activity  fct_actor_daily_activity
          │
  marts/metrics  metrics_active_developers_daily / _hourly
                 metrics_pull_request_flow_daily  metrics_review_activity_daily
          │
  reports        rpt_active_developer_reconciliation  rpt_metric_definition_stability
                 rpt_event_type_capture_coverage      rpt_pipeline_health
          │
          ▼  read-only connection
  assistant/     question ─▶ router (rules by default │ Claude if a key is set)
                         ─▶ one catalog entry + typed params (dates, enums)
                         ─▶ validation (window, enums) ──▶ refusal if invalid
                         ─▶ fixed SQL on the marts ─▶ template answer
                         ─▶ grounding check ─▶ optional LLM rephrasing (grounding-checked)
```

Every "active developer" number comes from **one** aggregate fact
(`fct_actor_hourly_activity`) and **one** macro file of definitions, so the
daily metric, the hourly metric and the reconciliation report cannot drift
apart.

---

## Quickstart

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export DBT_PROFILES_DIR=.            # Windows PowerShell: $env:DBT_PROFILES_DIR="."

# 1. Land 7 days of real events (168 hourly files, ~635 MB download, cached in data/raw/)
python -m ingest.load_gharchive --start 2026-12-01T00 --end 2026-12-07T23
#    For a quick run use a few hours instead: --start 2026-12-01T00 --end 2026-12-01T05

# 2. Build and test everything (models, contracts, data tests, unit tests)
dbt source freshness
dbt build

# 3. Python tests: contract, loader, and metric parity against the raw files
pytest -v

# 4. Browse docs and lineage
dbt docs generate && dbt docs serve

# 5. Ask questions (no key needed: deterministic router)
python -m assistant "How many active developers were there on 2026-12-03?"
python -m assistant --sql "What share of PR reviews came from AI agents?"
python -m assistant.server           # web page at http://127.0.0.1:8765

# Optional: route questions with Claude instead
pip install -r requirements-llm.txt
ant auth login                       # or set ANTHROPIC_API_KEY
python -m assistant --router llm "What share of PR reviews came from AI agents?"
```

Outputs land in `warehouse.duckdb` (schemas `raw`, `staging`, `intermediate`,
`marts`, `metrics`, `reports`, `reference`, `test_failures`). Rows that fail
a test are stored under `test_failures` so they can be inspected.

---

## Key design decisions and why

**1. The canonical "active developer" metric is chosen by measurement, not
taste.** Three definitions compete (all actors / humans with any event / humans
who pushed or opened a PR). Profiling showed that `PushEvent`, `CreateEvent` and
`DeleteEvent` appear in only 34 of 168 hours in this feed: capture is
intermittent. A push-based metric therefore swings with capture. Its hourly
coefficient of variation is **1.67**, against **0.18** for the canonical
definition (`rpt_metric_definition_stability`). The canonical metric counts
humans with at least one PR, PR review, issue, issue comment, commit comment
or discussion event. The other definitions are kept as columns, and
`rpt_active_developer_reconciliation` splits every actor-day between the
naive count and the canonical one into exactly one exclusion bucket.

**2. "Is this event type captured steadily?" is a statistical test, not a
hard-coded list.** A flat "present in ≥95% of hours" rule would wrongly flag
low-volume types (`DiscussionEvent`, ~1.4/hour, is *expected* to miss hours).
`rpt_event_type_capture_coverage` compares observed hourly coverage with the
coverage a steady Poisson stream at the same rate would give
(`1 − e^(−λ)`), minus a 3-standard-error band and a tolerance. That band keeps
short windows from flagging on noise. The check flagged
`PullRequestReviewCommentEvent` (54% of hours at ~84 events/hour), which I had
first included in the canonical metric, so it was removed.
`assert_canonical_event_types_are_steadily_captured` fails the build if a
qualifying type ever starts arriving intermittently.

**3. Keys are ids, never names.** Two different actors use the login
`Copilot`. 74 actors and 778 repositories changed name within the week.
`dim_actors` and `dim_repos` are keyed on GitHub ids (Type 1, latest name
wins), and the AI-agent list is keyed on `actor_id`. A unit test covers the
two-Copilots case.

**4. Bad upstream data is quarantined, not coerced.** The contract rejected 18
real `ForkEvent` records that arrived with `"repo": {}`. They sit in
`raw.github_events_quarantine` with their reasons and can be replayed. The
build fails if more than 0.1% of any hour is quarantined.

**5. Absence is recorded, never inferred.** Every requested hour gets a manifest
row (`loaded` / `missing_upstream` / `failed`). `dim_hours` spans the window,
so an hour missing from the manifest shows as `not_requested` and fails the
completeness test. A 404 never quietly becomes "zero events".

**6. Left-censoring is explicit.** A PR opened before the window first appears
as e.g. `merged`. `fct_pull_requests` leaves `opened_at`, author and
`hours_open_to_merge` null for those PRs rather than guessing, and flags them
with `is_opened_in_window = false`.

**7. Source drift is absorbed in staging.** Current payloads say
`action = 'merged'`; older ones said `action = 'closed'` with
`pull_request.merged = true`. `stg_github__pull_request_events` maps both to
`lifecycle_state = 'merged'`, and a unit test covers both shapes.

**8. The landing payload is projected.** Only payload fields downstream models
use are landed (`PAYLOAD_SCALARS` / `PAYLOAD_OBJECTS` in the loader). The
original files stay cached, so a field can be added later by changing the
projection and reloading with `--force`.

**9. The LLM chooses a metric; it never writes SQL or produces a number.**
The assistant has a catalog of six governed question types
(`assistant/catalog.py`), each a fixed, parameterised query on a tested mart
plus a template that renders the rows. A router only picks a catalog entry and
fills typed parameters (dates and enums). The default router is rule-based and
needs no key. With credentials, Claude does the routing through strict tool
schemas generated from the same catalog, and a `cannot_answer` tool. Either
way, every parameter goes through the same validation, so a date outside the
loaded window or an unknown enum is refused. A question that maps to nothing
(forecasts, revenue, "total weekly developers", which would mean adding daily
distinct counts) is refused with the reason, not approximated. If Claude
rephrases an answer, the rephrasing may only contain numbers the template
answer already has; otherwise it is discarded. The template itself is checked
against its query rows on every answer, and the connection is read-only. This
is the same idea as the dbt layer: one governed definition per metric, reused
everywhere, here exposed in plain English.

---

## How correctness is tested

| Layer | What | Count |
|---|---|---|
| Source contract (pytest) | each required field, type and rule; payload projection; file naming | 18 |
| Loader (pytest) | quarantine reasons, manifest rows, idempotent re-run and forced reload, retry of a missing hour, corrupt file handling | 4 |
| **Metric parity (pytest)** | recomputes events, actors, actor types, all four daily definitions, reconciliation buckets, review activity, PR flow (by author type), hourly definition stability and pipeline-health counts **in plain Python from the raw `.json.gz` files** (no SQL, no dbt; `tests/independent.py`), and requires exact equality with the marts | 8 |
| dbt data tests | unique / not_null / relationships / accepted_values; grain (`unique_combination_of_columns`); Type 2 integrity (`no_overlapping_intervals`, `exactly_one_current_row`); business rules (merged is terminal, definitions are nested, reconciliation ties out); cross-layer row-count reconciliation; completeness; quarantine rate; volume monitor (warn) | 95 |
| dbt unit tests | PR action normalisation across payload shapes; actor classification rules; PR state replay (repeat collapsing, same-second tie-break); the four metric definitions; intermittent-capture detection | 5 |
| Model contracts | column names and types plus `not_null` / `primary_key` constraints, enforced at build | 13 models |
| **Assistant grounding (pytest)** | asks the assistant each question type in plain English, extracts **every number in the answer text**, and requires that multiset to equal the numbers computed independently from the raw files: nothing extra, nothing missing, nothing off by rounding | 10 |
| Assistant guardrails (pytest) | refusals (forecasts, revenue, out-of-window dates, non-additive totals, SQL text, off-topic) run no query and state no figures; read-only connection; a template that states an unsupported number raises; LLM path with a fake client (request shape, `cannot_answer`, free-text replies, model refusals, unknown tools, bad dates, invented numbers in rephrasing) and through the real Anthropic SDK over a mock HTTP transport | 25 |

**Do the tests catch real bugs?** During development I injected bugs by hand,
one at a time, to check (this is not automated in the repo):

| Injected bug | Caught by |
|---|---|
| Canonical metric also counts AI agents | `test_active_developer_definitions` (unit test) |
| `actor_id` cast to varchar in `dim_actors` | enforced contract (build error) |
| Deduplication removed from staging | `unique_stg_github__events_event_id` |
| `PushEvent` marked as qualifying in the seed | `assert_canonical_event_types_are_steadily_captured` |
| CamelCase "…Bot" rule dropped from actor classification | **only** the parity test (4 of 5 failed at the time) and the classification unit test; all 95 dbt data tests still passed |
| Assistant template reads the wrong column for the canonical metric | **only** the assistant grounding test (2 failed); all 25 guardrail tests still passed, because the wrong numbers did come from real query rows |

The last two rows are why the independent-recomputation tests exist:
structural checks (dbt data tests, "is this number in the query result?")
check shape. They cannot tell you a number is wrong.

---

## What the data showed (2026-12-01 00:00 to 2026-12-07 23:00 UTC)

All figures come from the models named and are reproducible with the
quickstart.

* 812,158 source records read across 168 hourly files. 812,140 passed the
  contract, 18 were quarantined, and 1 duplicate event (the same line twice in
  one file) was removed in staging, leaving 812,139 rows in `fct_events`
  (`rpt_pipeline_health`).
* 286,034 actors (278,968 human, 7,052 bot, 14 curated AI agents) and 373,990
  repositories (`dim_actors`, `dim_repos`).
* Canonical daily active developers: 23,568 to 31,638 per day
  (`metrics_active_developers_daily`). On average 47% of actors active on a
  given day were excluded because they had no qualifying activity (mostly
  stars, forks and intermittently captured pushes), and 4% were bots
  (`rpt_active_developer_reconciliation`).
* The 14 curated AI-agent accounts made 28.8% of the captured PR review
  events over the week (14,742 of 51,175). Humans made 53.8%, other bots 17.4%
  (`metrics_review_activity_daily`). Read this alongside the scope notes
  below.

---

## Honest scope

**Real vs. synthetic.** All warehouse data is real public GitHub Archive data.
**Nothing in the warehouse is synthetic or simulated.** The only hand-built
records are small fixtures inside `tests/test_ingest.py` (loader tests that
need no network) and the dbt unit-test fixtures in the YAML files. Neither
reaches the warehouse.

**The feed is a partial sample in this period.** A late-2026 hourly file is
about 30× smaller than a mid-2025 hour I spot-checked (median 3.9 MB vs 92 MB). Of 73,179 PRs seen reaching
merged/closed, only 577 (0.79%) also have their "opened" event in the feed
(`rpt_pipeline_health.pr_lifecycle_completeness`), and only 545 PRs have both
an open and a merge time. So:
* All counts are of actors and events **observed in GH Archive**, not GitHub's
  true totals.
* `fct_pull_request_state_history` is correct for what is captured (and
  unit-tested on complete lifecycles), but most PRs in this window show one
  observed state.
* `median_hours_open_to_merge` rests on 545 PRs and leans toward fast PRs
  (a 7-day window cannot see a 10-day PR). Do not read it as overall cycle
  time.
* I have not verified *why* upstream capture is partial. I only measured that
  it is. Whether the sampling is even across actor types is unknown, so the
  AI-agent review share describes this feed, not GitHub as a whole.

**Classification is heuristic.** Bots are detected by the `[bot]` suffix
(GitHub App accounts) plus a name heuristic. AI agents are a hand-curated list
of 14 accounts seen in this week of data. Many self-hosted agent apps exist
and are classified as `bot`, so the AI-agent share is a lower bound.

**What the parity test proves, and what it doesn't.** It proves the dbt models
compute what the written definitions say, by matching an independent
implementation on the same raw files. It does not validate against an external
ground truth. Both sides share the source contract check and the seed CSVs,
because those *are* the definitions.

**The LLM path has not been run against the live API.** It is tested with a
fake client and through the real Anthropic SDK over a mock HTTP transport, so
the request shape, tool schemas and every guardrail are covered. But I have
not measured how well a real model routes real questions; there is no routing
eval. The rule-based router is keyword-driven: it refuses phrasings it doesn't
recognise rather than guessing, so it is safe but not clever. The catalog
covers six question types only.

**Freshness.** `dbt source freshness` measures when data was last *loaded*.
The data is a fixed historical window, so event-time lag is large by design.
It is reported (`rpt_pipeline_health.event_lag_hours_at_load`) rather than
alerted on.

**Not included.** No production orchestration (Airflow/Dagster), no cloud
warehouse, no BI dashboard, no semantic-layer / MetricFlow definitions, no
users. CI (`.github/workflows/ci.yml`) runs the full pipeline on a 6-hour
window, not the full 168-hour demo load.

---

## Repository layout

```
contracts/github_events.yml        source contract
ingest/load_gharchive.py           download, contract check, land, manifest
models/staging|intermediate|marts|reports
models/docs.md                     metric definitions and model docs
macros/active_developer_definitions.sql   the one home of the metric definitions
macros/tests/                      custom generic tests (Type 2 integrity, grain, expressions)
seeds/event_types.csv              business-owned event taxonomy
seeds/ai_agent_accounts.csv        curated AI-agent accounts (by actor_id)
tests/dbt/                         singular dbt tests (business rules, reconciliation, monitoring)
assistant/catalog.py               governed question types: params, fixed SQL, answer templates
assistant/router_rules.py          default router (no key)
assistant/router_llm.py            optional Claude router (strict tools) + grounded rephrasing
assistant/grounding.py             number-grounding check
assistant/engine.py, server.py     ask(); CLI (python -m assistant) and web page
tests/independent.py               plain-Python recomputation from the raw files
tests/test_*.py                    pytest: contract, loader, metric parity, assistant grounding + guardrails
.github/workflows/ci.yml           ingest 6 hours → freshness → dbt build → pytest → assistant smoke test → docs
```

Stack: Python 3.13, dbt Core 1.12, dbt-duckdb 1.12, DuckDB 2.0, pytest; optional Anthropic Python SDK 2.24 (Claude Opus 5.5).
Data © GitHub, via GH Archive.
