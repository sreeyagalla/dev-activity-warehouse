-- Event fact (grain: event_id). Built incrementally: each run adds only rows
-- loaded since the last run. delete+insert on event_id means a reloaded source
-- hour replaces its rows instead of duplicating them.
{{
    config(
        materialized='incremental',
        unique_key='event_id',
        incremental_strategy='delete+insert',
        on_schema_change='fail'
    )
}}

select
    event_id,
    event_type,
    created_at,
    event_hour,
    event_date,
    actor_id,
    repo_id,
    org_id,
    action,
    pr_id,
    issue_id,
    review_state,
    _loaded_at
from {{ ref('stg_github__events') }}

{% if is_incremental() %}
where _loaded_at > (select coalesce(max(_loaded_at), timestamp '1970-01-01') from {{ this }})
{% endif %}
