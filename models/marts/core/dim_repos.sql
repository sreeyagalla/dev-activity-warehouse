-- Repository dimension (grain: repo_id). Type 1: name and org reflect the
-- latest observation. repo_id is the key because repos get renamed and
-- transferred (778 repo_ids had more than one name in the 2026-12-01..07 load).
with events as (

    select repo_id, repo_name, repo_owner_login, org_id, org_login, created_at, event_id
    from {{ ref('stg_github__events') }}

),

current_name as (

    select repo_id, repo_name as current_repo_name, repo_owner_login as current_owner_login
    from events
    qualify row_number() over (partition by repo_id order by created_at desc, event_id desc) = 1

),

current_org as (

    select repo_id, org_id, org_login
    from events
    where org_id is not null
    qualify row_number() over (partition by repo_id order by created_at desc, event_id desc) = 1

),

activity as (

    select
        repo_id,
        count(distinct repo_name) as name_count,
        min(created_at)           as first_seen_at,
        max(created_at)           as last_seen_at,
        count(*)                  as event_count
    from events
    group by repo_id

)

select
    a.repo_id,
    n.current_repo_name,
    n.current_owner_login,
    o.org_id,
    o.org_login,
    o.org_id is not null as is_org_owned,
    a.name_count,
    a.first_seen_at,
    a.last_seen_at,
    a.event_count
from activity as a
inner join current_name as n using (repo_id)
left join current_org as o using (repo_id)
