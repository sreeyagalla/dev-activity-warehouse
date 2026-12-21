-- Accumulating-snapshot fact for pull requests (grain: pr_id): one row per PR
-- seen in any PullRequestEvent in the loaded window.
--
-- Left-censoring: a PR opened before the window shows up first as e.g.
-- "merged" with no "opened" event. opened_at, author_actor_id and
-- hours_open_to_merge are null for those PRs instead of guessed, and
-- is_opened_in_window lets metrics restrict to PRs whose whole life is visible.
with pr_events as (

    select * from {{ ref('stg_github__pull_request_events') }}

),

rollup as (

    select
        pr_id,
        any_value(repo_id)                                                   as repo_id,
        any_value(pr_number)                                                 as pr_number,
        min(created_at)                                                      as first_observed_at,
        min(created_at) filter (where action = 'opened')                     as opened_at,
        arg_min(actor_id, created_at) filter (where action = 'opened')       as author_actor_id,
        max(created_at) filter (where lifecycle_state = 'merged')            as merged_at,
        arg_max(actor_id, created_at) filter (where lifecycle_state = 'merged') as merged_by_actor_id,
        max(created_at) filter (where lifecycle_state = 'closed')            as last_closed_at,
        count(*) filter (where action = 'reopened')                          as reopen_count,
        count(*)                                                             as event_count
    from pr_events
    group by pr_id

),

current_state as (

    select pr_id, state as current_state
    from {{ ref('fct_pull_request_state_history') }}
    where is_current

)

select
    r.pr_id,
    r.repo_id,
    r.pr_number,
    coalesce(c.current_state, 'unobserved')  as current_state,
    r.opened_at is not null                  as is_opened_in_window,
    r.first_observed_at,
    r.opened_at,
    r.author_actor_id,
    r.merged_at,
    r.merged_by_actor_id,
    r.last_closed_at,
    r.reopen_count,
    r.event_count,
    case
        when r.opened_at is not null and r.merged_at is not null
            then round(date_diff('second', r.opened_at, r.merged_at) / 3600.0, 4)
    end                                      as hours_open_to_merge
from rollup as r
left join current_state as c using (pr_id)
