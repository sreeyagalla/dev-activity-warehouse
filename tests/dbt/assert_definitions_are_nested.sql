-- The definitions are nested filters, so on every day and every hour:
--   active_developers <= active_humans_any_event <= active_actors_any_event
--   active_code_shippers <= active_humans_any_event
-- A violation means a definition stopped being a subset of the one above it.
select 'daily' as grain, cast(date_day as timestamp) as period_start, *
    exclude (date_day)
from {{ ref('metrics_active_developers_daily') }}
where not (active_developers <= active_humans_any_event
       and active_humans_any_event <= active_actors_any_event
       and active_code_shippers <= active_humans_any_event)

union all by name

select 'hourly' as grain, hour_start as period_start, *
    exclude (hour_start, date_day, load_status)
from {{ ref('metrics_active_developers_hourly') }}
where not (active_developers <= active_humans_any_event
       and active_humans_any_event <= active_actors_any_event
       and active_code_shippers <= active_humans_any_event)
