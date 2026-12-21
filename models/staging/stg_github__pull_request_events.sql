-- One row per PullRequestEvent (grain: event_id), with the action normalised
-- to a lifecycle state.
--
-- Source schema drift handled here: in this period the feed sends
-- action='merged' for a merge. Older payloads sent action='closed' with
-- pull_request.merged=true. Both map to lifecycle_state='merged' so downstream
-- models do not care which shape arrived.
select
    event_id,
    pr_id,
    pr_number,
    repo_id,
    actor_id,
    created_at,
    action,
    case
        when action in ('opened', 'reopened')                                then 'open'
        when action = 'merged'                                              then 'merged'
        when action = 'closed' and coalesce(pr_legacy_merged_flag, false)   then 'merged'
        when action = 'closed'                                              then 'closed'
        -- labeled, assigned, synchronize, ...: not a lifecycle change
    end as lifecycle_state
from {{ ref('stg_github__events') }}
where event_type = 'PullRequestEvent'
  and pr_id is not null
