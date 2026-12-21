-- One row per GitHub event (grain: event_id).
-- Upstream sometimes emits the same line twice, so dedupe here on event_id,
-- keeping the most recently loaded copy.
with source as (

    select * from {{ source('github_archive', 'github_events') }}

),

deduplicated as (

    select *
    from source
    qualify row_number() over (
        partition by event_id
        order by _loaded_at desc, _source_file desc
    ) = 1

)

select
    cast(event_id as bigint)                                   as event_id,
    event_type,
    created_at,
    date_trunc('hour', created_at)                             as event_hour,
    cast(created_at as date)                                   as event_date,
    actor_id,
    actor_login,
    repo_id,
    repo_name,
    split_part(repo_name, '/', 1)                              as repo_owner_login,
    org_id,
    org_login,
    is_public,
    payload ->> 'action'                                       as action,
    try_cast(payload -> 'pull_request' ->> 'id' as bigint)     as pr_id,
    try_cast(payload -> 'pull_request' ->> 'number' as integer) as pr_number,
    -- Older payloads signalled a merge as action=closed + pull_request.merged=true.
    try_cast(payload -> 'pull_request' ->> 'merged' as boolean) as pr_legacy_merged_flag,
    try_cast(payload -> 'issue' ->> 'id' as bigint)            as issue_id,
    try_cast(payload -> 'issue' ->> 'is_pull_request' as boolean) as issue_is_pull_request,
    payload -> 'review' ->> 'state'                            as review_state,
    _source_file,
    _source_hour,
    _loaded_at
from deduplicated
