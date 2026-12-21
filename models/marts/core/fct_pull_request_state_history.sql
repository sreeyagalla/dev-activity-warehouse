-- Type 2 history of pull request state (grain: pr_id + state_seq), built from
-- the append-only event log. Each row is one state with a validity window:
-- valid_to is null for the current state.
select
    pr_id || '-' || state_seq                 as pr_state_key,
    pr_id,
    repo_id,
    state_seq,
    state,
    valid_from,
    valid_to,
    valid_to is null                          as is_current,
    changed_by_actor_id,
    source_event_id
from {{ ref('int_pull_request_state_changes') }}
