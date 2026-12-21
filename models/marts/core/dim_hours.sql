-- Hour dimension (grain: hour_start) covering every hour from the first to the
-- last requested source hour, with that hour's load status. An hour inside the
-- window with no manifest row shows as 'not_requested', which fails the
-- completeness test.
with bounds as (

    select min(source_hour) as first_hour, max(source_hour) as last_hour
    from {{ ref('stg_github__load_manifest') }}

),

spine as (

    select unnest(generate_series(first_hour, last_hour, interval 1 hour)) as hour_start
    from bounds

)

select
    s.hour_start,
    cast(s.hour_start as date)                 as date_day,
    hour(s.hour_start)                         as hour_of_day,
    dayname(s.hour_start)                      as day_name,
    isodow(s.hour_start) >= 6                  as is_weekend,
    coalesce(m.load_status, 'not_requested')   as load_status,
    coalesce(m.rows_read, 0)                   as rows_read,
    coalesce(m.rows_accepted, 0)               as rows_accepted,
    coalesce(m.rows_quarantined, 0)            as rows_quarantined
from spine as s
left join {{ ref('stg_github__load_manifest') }} as m
    on m.source_hour = s.hour_start
