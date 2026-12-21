-- Hourly active developers under each competing definition (grain: hour_start).
-- Starts from dim_hours so an hour with no events shows zeros instead of
-- disappearing.
with hourly as (

    select
        event_hour,
        {{ active_developer_measures() }}
    from {{ ref('fct_actor_hourly_activity') }}
    group by event_hour

)

select
    h.hour_start,
    h.date_day,
    h.load_status,
    coalesce(m.active_actors_any_event, 0) as active_actors_any_event,
    coalesce(m.active_humans_any_event, 0) as active_humans_any_event,
    coalesce(m.active_code_shippers, 0)    as active_code_shippers,
    coalesce(m.active_developers, 0)       as active_developers
from {{ ref('dim_hours') }} as h
left join hourly as m on m.event_hour = h.hour_start
