-- The reconciliation report must explain the whole gap between the naive count
-- and the canonical metric: per day, the buckets sum to active_actors_any_event
-- and the counted bucket equals active_developers. Returns days that do not tie out.
with buckets as (

    select
        date_day,
        sum(actor_count)                                                        as total_in_buckets,
        sum(actor_count) filter (where bucket = 'counted_active_developer')     as counted
    from {{ ref('rpt_active_developer_reconciliation') }}
    group by date_day

)

select m.date_day, m.active_actors_any_event, b.total_in_buckets, m.active_developers, b.counted
from {{ ref('metrics_active_developers_daily') }} as m
full outer join buckets as b using (date_day)
where m.active_actors_any_event is distinct from b.total_in_buckets
   or m.active_developers is distinct from coalesce(b.counted, 0)
