-- Aggregate fact: one row per actor per hour with any activity (grain: actor_id + event_hour).
--
-- Every "active developer" definition and the reconciliation report read from
-- this one model, so the definitions differ only in their filters and never
-- in how activity is rolled up.
with events as (

    select
        f.actor_id,
        f.event_hour,
        f.event_type,
        f.action,
        t.counts_toward_active_developer
    from {{ ref('fct_events') }} as f
    inner join {{ ref('dim_event_types') }} as t using (event_type)

)

select
    e.actor_id,
    e.event_hour,
    cast(e.event_hour as date)                                   as event_date,
    a.actor_type,
    count(*)                                                     as event_count,
    bool_or(e.counts_toward_active_developer)                    as has_qualifying_activity,
    bool_or(e.event_type = 'PushEvent'
            or (e.event_type = 'PullRequestEvent' and e.action = 'opened')) as has_push_or_pr_opened
from events as e
inner join {{ ref('dim_actors') }} as a using (actor_id)
group by all
