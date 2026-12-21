-- Explains the gap between the naive count (A: any actor, any event) and the
-- canonical active_developers metric (grain: date_day + bucket). Each
-- actor-day lands in exactly one bucket, so per day:
--   sum(actor_count) = metrics_active_developers_daily.active_actors_any_event
--   counted_active_developer = metrics_active_developers_daily.active_developers
-- tests/dbt/assert_reconciliation_ties_out.sql checks both.
with bucketed as (

    select
        event_date as date_day,
        {{ active_developer_bucket() }} as bucket
    from {{ ref('fct_actor_daily_activity') }}

)

select
    date_day,
    bucket,
    count(*) as actor_count,
    round(count(*) / sum(count(*)) over (partition by date_day), 6) as share_of_all_actors
from bucketed
group by date_day, bucket
