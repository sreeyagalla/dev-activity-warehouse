-- One-row pipeline health summary: completeness, contract quarantine,
-- deduplication and freshness, for stakeholders who want "can I trust today's
-- numbers?" without reading test logs.
with manifest as (

    select * from {{ ref('stg_github__load_manifest') }}

),

raw_counts as (

    select count(*) as raw_rows, count(distinct event_id) as distinct_event_ids
    from {{ source('github_archive', 'github_events') }}

),

pull_requests as (

    -- Of PRs seen reaching a terminal state (merged/closed), the share whose
    -- "opened" event is also in the feed. Low values mean the feed is a partial
    -- sample and per-PR lifecycles are mostly incomplete.
    select
        count(*) filter (where current_state in ('merged', 'closed'))                         as prs_terminal,
        count(*) filter (where current_state in ('merged', 'closed') and is_opened_in_window) as prs_terminal_with_open_observed
    from {{ ref('fct_pull_requests') }}

),

fact as (

    select count(*) as fact_rows, max(created_at) as newest_event_at, max(_loaded_at) as last_loaded_at
    from {{ ref('fct_events') }}

)

select
    min(m.source_hour)                                          as first_source_hour,
    max(m.source_hour)                                          as last_source_hour,
    count(*)                                                    as hours_requested,
    count(*) filter (where m.load_status = 'loaded')            as hours_loaded,
    count(*) filter (where m.load_status = 'missing_upstream')  as hours_missing_upstream,
    count(*) filter (where m.load_status = 'failed')            as hours_failed,
    sum(m.rows_read)                                            as rows_read,
    sum(m.rows_accepted)                                        as rows_accepted,
    sum(m.rows_quarantined)                                     as rows_quarantined,
    round(sum(m.rows_quarantined) / nullif(sum(m.rows_read), 0), 6) as quarantine_rate,
    any_value(r.raw_rows) - any_value(r.distinct_event_ids)     as duplicate_rows_removed,
    any_value(f.fact_rows)                                      as fact_rows,
    any_value(f.newest_event_at)                                as newest_event_at,
    any_value(f.last_loaded_at)                                 as last_loaded_at,
    round(date_diff('minute', any_value(f.newest_event_at), any_value(f.last_loaded_at)) / 60.0, 2)
                                                                as event_lag_hours_at_load,
    any_value(p.prs_terminal)                                   as prs_terminal,
    any_value(p.prs_terminal_with_open_observed)                as prs_terminal_with_open_observed,
    round(any_value(p.prs_terminal_with_open_observed) / nullif(any_value(p.prs_terminal), 0), 6)
                                                                as pr_lifecycle_completeness
from manifest as m
cross join raw_counts as r
cross join fact as f
cross join pull_requests as p
