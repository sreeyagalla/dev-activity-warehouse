-- How much each competing definition swings hour to hour (grain: definition).
-- A definition built on an event type the feed captures only intermittently
-- swings far more, which is measured evidence for picking the canonical one.
with hourly as (

    select * from {{ ref('metrics_active_developers_hourly') }}
    where load_status = 'loaded'

),

unpivoted as (

    unpivot hourly
    on active_actors_any_event, active_humans_any_event, active_code_shippers, active_developers
    into name definition value hourly_value

)

select
    definition,
    count(*)                                              as loaded_hours,
    round(avg(hourly_value), 2)                           as mean_per_hour,
    round(median(hourly_value), 2)                        as median_per_hour,
    min(hourly_value)                                     as min_per_hour,
    max(hourly_value)                                     as max_per_hour,
    round(stddev_samp(hourly_value) / nullif(avg(hourly_value), 0), 4) as coefficient_of_variation,
    round(max(hourly_value) / nullif(median(hourly_value), 0), 2)      as peak_to_median_ratio
from unpivoted
group by definition
