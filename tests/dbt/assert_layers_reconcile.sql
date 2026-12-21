-- Row counts must reconcile across layers:
--   manifest rows_accepted = rows in raw.github_events
--   distinct event_ids in raw = rows in stg_github__events = rows in fct_events
-- Any mismatch means rows were lost or duplicated between layers.
with counts as (

    select
        (select sum(rows_accepted) from {{ ref('stg_github__load_manifest') }})         as manifest_rows_accepted,
        (select count(*) from {{ source('github_archive', 'github_events') }})          as raw_rows,
        (select count(distinct event_id) from {{ source('github_archive', 'github_events') }}) as raw_distinct_event_ids,
        (select count(*) from {{ ref('stg_github__events') }})                          as staging_rows,
        (select count(*) from {{ ref('fct_events') }})                                  as fact_rows

)

select *
from counts
where manifest_rows_accepted <> raw_rows
   or raw_distinct_event_ids <> staging_rows
   or staging_rows <> fact_rows
