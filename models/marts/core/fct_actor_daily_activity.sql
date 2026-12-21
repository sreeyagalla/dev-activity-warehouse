-- Aggregate fact: one row per actor per day with any activity
-- (grain: actor_id + event_date). A rollup of fct_actor_hourly_activity.
select
    actor_id,
    event_date,
    actor_type,
    cast(sum(event_count) as bigint) as event_count,
    count(*)                         as active_hours,
    bool_or(has_qualifying_activity) as has_qualifying_activity,
    bool_or(has_push_or_pr_opened)   as has_push_or_pr_opened
from {{ ref('fct_actor_hourly_activity') }}
group by all
