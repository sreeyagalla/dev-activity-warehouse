{% docs __overview__ %}
# Developer activity warehouse

A dbt + DuckDB warehouse over real, public GitHub Archive events, which stand
in for product usage events of a developer-tools product.

**Layers**

* `raw` (landed by `ingest/load_gharchive.py`): append-only events, a
  quarantine table for records that broke the source contract, and a load
  manifest with one row per requested hour.
* `staging`: typed, deduplicated, payload fields extracted. Source schema
  drift handled here.
* `intermediate`: actor classification and PR state-change replay.
* `marts` (core): dimensions and facts with an enforced contract and a
  stated grain.
* `metrics`: company metrics, with one canonical definition of active
  developers.
* `reports`: reconciliation, metric stability, capture coverage, pipeline
  health.

Start with **metrics_active_developers_daily** and
**rpt_active_developer_reconciliation**, then **rpt_pipeline_health**.
{% enddocs %}

{% docs metric_active_developers %}
**Active developers: canonical definition**

> The number of distinct **human** GitHub actors with at least one
> **qualifying collaboration event** in the period.

* *Human*: actor_type = 'human' in dim_actors. Bots (GitHub App `[bot]`
  accounts and name-heuristic bots) and curated AI agents are excluded.
* *Qualifying*: event types with `counts_toward_active_developer = true` in
  `seeds/event_types.csv`: PullRequestEvent, PullRequestReviewEvent,
  IssuesEvent, IssueCommentEvent, CommitCommentEvent, DiscussionEvent
  (PullRequestReviewThreadEvent too, though none were captured in the
  loaded window).

**Competing definitions this replaces** (kept as columns so each team can
see how its old number relates):

| column | definition | why it is not canonical |
|---|---|---|
| active_actors_any_event | any actor, any event | counts bots (github-actions[bot] alone has ~90k events/week) |
| active_humans_any_event | humans, any event | counts stars and forks, which are interest, not development |
| active_code_shippers | humans who pushed or opened a PR | PushEvent appears in only ~20% of hours in this feed, so the number swings with capture (hourly CV ~1.7 against ~0.17 canonical) |

Why each actor-day is excluded is in **rpt_active_developer_reconciliation**,
and `assert_reconciliation_ties_out` checks that the buckets add up exactly.
`assert_canonical_event_types_are_steadily_captured` fails the build if a
qualifying event type starts arriving intermittently.

**Scope**: counts are of actors seen in the GH Archive feed, which in this
period behaves like a partial sample of GitHub, not GitHub's full population.
{% enddocs %}

{% docs dim_actors %}
Actor dimension (grain: actor_id). Type 1 (latest login wins). actor_type
comes from ordered, traceable rules (`classification_rule`). Keyed on id
because logins are neither unique nor stable: two different actors use the
login "Copilot", and 74 actors changed login within one week.
{% enddocs %}

{% docs dim_repos %}
Repository dimension (grain: repo_id). Type 1 (latest name and org win).
current_repo_name is deliberately not tested as unique: repos are renamed and
transferred (778 repo_ids had more than one name in one week), so a name can
move between ids. Always join on repo_id.
{% enddocs %}

{% docs fct_events %}
Event fact (grain: event_id). Incremental with delete+insert on event_id,
watermarked on `_loaded_at`: a run adds only newly landed rows, and a reloaded
hour replaces its rows instead of duplicating them. Foreign keys to
dim_actors, dim_repos, dim_event_types and dim_hours are all tested. A new
upstream event type missing from the seed fails the relationships test.
{% enddocs %}

{% docs fct_pull_request_state_history %}
Type 2 history of pull request state (grain: pr_id + state_seq), built by
replaying the append-only PullRequestEvent log: change-data-capture applied
to an event stream. Tested so that windows never overlap and hand off with
no gaps, each PR has exactly one current row, and nothing follows "merged".

**Data limitation**: in this period the feed captures only part of each PR's
lifecycle (see rpt_pipeline_health.pr_lifecycle_completeness), so most PRs
show a single observed state. The replay logic is covered by unit tests
with complete lifecycles.
{% enddocs %}

{% docs fct_pull_requests %}
Accumulating-snapshot fact (grain: pr_id): one row per PR seen in any
PullRequestEvent. Milestone timestamps (opened, merged, last closed) and
derived durations. PRs opened before the window are left-censored: their
opened_at, author and hours_open_to_merge are null instead of guessed.
{% enddocs %}
