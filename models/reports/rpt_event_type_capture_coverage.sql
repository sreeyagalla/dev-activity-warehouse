-- Is each event type captured steadily, or only in some hours?
-- (grain: event_type)
--
-- An event type that arrives at an average lambda events/hour as a steady
-- (Poisson) stream shows up in a given hour with probability 1 - exp(-lambda).
-- If its observed hourly coverage falls well short of that, the gaps are not
-- low volume; they are upstream capture gaps. Low-volume types such as
-- DiscussionEvent (~1.4/hour) are expected to miss hours and are not flagged.
--
-- "Well short" means below expected - 3 binomial standard errors - a fixed
-- tolerance. The standard-error term stops short load windows (e.g. 6 hours
-- in CI) from flagging low-volume types on noise. The tolerance absorbs the
-- day/night swing that a constant-rate Poisson model ignores.
-- Metrics built on a flagged type measure capture, not behaviour, so the
-- canonical metric must not use them (tests/dbt/assert_canonical_event_types_are_steadily_captured.sql).
with loaded_hours as (

    select hour_start from {{ ref('dim_hours') }} where load_status = 'loaded'

),

type_hours as (

    select t.event_type, h.hour_start
    from {{ ref('dim_event_types') }} as t
    cross join loaded_hours as h

),

counts as (

    select event_type, event_hour, count(*) as events
    from {{ ref('fct_events') }}
    group by all

),

filled as (

    select th.event_type, th.hour_start, coalesce(c.events, 0) as events
    from type_hours as th
    left join counts as c
        on c.event_type = th.event_type and c.event_hour = th.hour_start

),

stats as (

    select
        event_type,
        count(*)                                                   as loaded_hours,
        count(*) filter (where events > 0)                         as hours_present,
        sum(events)                                                as total_events,
        avg(events)                                                as mean_events_per_hour,
        stddev_samp(events) / nullif(avg(events), 0)               as coefficient_of_variation
    from filled
    group by event_type

)

select
    s.event_type,
    t.event_category,
    t.counts_toward_active_developer,
    s.loaded_hours,
    s.hours_present,
    s.total_events,
    round(s.mean_events_per_hour, 2)                               as mean_events_per_hour,
    round(s.hours_present / s.loaded_hours, 4)                     as hourly_coverage,
    round(s.expected_coverage, 4)                                  as expected_coverage_if_steady,
    round(s.coefficient_of_variation, 4)                           as coefficient_of_variation,
    (s.hours_present / s.loaded_hours)
        < s.expected_coverage
          - 3 * sqrt(s.expected_coverage * (1 - s.expected_coverage) / s.loaded_hours)
          - {{ var('intermittent_capture_tolerance') }}            as is_intermittently_captured
from (select *, 1 - exp(-mean_events_per_hour) as expected_coverage from stats) as s
inner join {{ ref('dim_event_types') }} as t using (event_type)
