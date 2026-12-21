-- One row per pull request lifecycle *change* (grain: pr_id + state_seq).
--
-- Replays the append-only PullRequestEvent log in order, keeping only events
-- that change state, so repeats (e.g. two "closed" events in a row) are
-- collapsed. Ties on created_at are broken by event_id, which GitHub assigns
-- in increasing order.
with lifecycle as (

    select *
    from {{ ref('stg_github__pull_request_events') }}
    where lifecycle_state is not null

),

with_previous as (

    select
        *,
        lag(lifecycle_state) over (partition by pr_id order by created_at, event_id) as previous_state
    from lifecycle

),

changes as (

    select *
    from with_previous
    where previous_state is null or previous_state <> lifecycle_state

)

select
    pr_id,
    repo_id,
    row_number() over (partition by pr_id order by created_at, event_id) as state_seq,
    lifecycle_state                                                    as state,
    created_at                                                         as valid_from,
    lead(created_at) over (partition by pr_id order by created_at, event_id) as valid_to,
    actor_id                                                           as changed_by_actor_id,
    event_id                                                           as source_event_id
from changes
