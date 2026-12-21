{{ config(severity='warn') }}
-- Volume monitor (warning): a loaded hour with far fewer rows than the median
-- hour may be a truncated upstream file. Only low outliers are flagged: high
-- bursts are real in this feed (intermittent PushEvent capture).
with loaded as (

    select hour_start, rows_accepted
    from {{ ref('dim_hours') }}
    where load_status = 'loaded'

),

baseline as (

    select median(rows_accepted) as median_rows from loaded

)

select l.hour_start, l.rows_accepted, b.median_rows
from loaded as l
cross join baseline as b
where l.rows_accepted < {{ var('min_hourly_volume_ratio') }} * b.median_rows
