-- Pull request flow per day and author type (grain: date_day + author_type).
--
-- author_type is 'unknown_opened_before_window' for PRs merged in the window
-- but opened before it, since their author is not in the loaded events.
-- median_hours_open_to_merge covers only PRs opened *and* merged inside the
-- window, so it leans toward short-lived PRs (a 7-day window cannot see a
-- 10-day PR). Read it as "time to merge for fast PRs", not overall cycle time.
with prs as (

    select
        p.*,
        coalesce(a.actor_type, 'unknown_opened_before_window') as author_type
    from {{ ref('fct_pull_requests') }} as p
    left join {{ ref('dim_actors') }} as a on a.actor_id = p.author_actor_id

),

opened as (

    select cast(opened_at as date) as date_day, author_type, count(*) as prs_opened
    from prs
    where opened_at is not null
    group by all

),

merged as (

    select
        cast(merged_at as date)                                  as date_day,
        author_type,
        count(*)                                                 as prs_merged,
        count(hours_open_to_merge)                               as prs_merged_with_known_open_time,
        median(hours_open_to_merge)                              as median_hours_open_to_merge
    from prs
    where merged_at is not null
    group by all

)

select
    coalesce(o.date_day, m.date_day)        as date_day,
    coalesce(o.author_type, m.author_type)  as author_type,
    coalesce(o.prs_opened, 0)               as prs_opened,
    coalesce(m.prs_merged, 0)               as prs_merged,
    coalesce(m.prs_merged_with_known_open_time, 0) as prs_merged_with_known_open_time,
    m.median_hours_open_to_merge
from opened as o
full outer join merged as m
    on o.date_day = m.date_day and o.author_type = m.author_type
