-- One row per actor (grain: actor_id), classified as human / bot / ai_agent.
--
-- Rules, first match wins:
--   1. actor_id is on the curated AI agent list  -> ai_agent (curated_ai_agent_list)
--   2. login ends in "[bot]" (GitHub App account) -> bot      (github_app_suffix)
--   3. login looks like a bot: "-bot", "_bot", "-robot", or CamelCase "...Bot"
--                                                 -> bot      (name_heuristic)
--   4. otherwise                                  -> human    (default_human)
--
-- Classification keys on actor_id, never on login: in this data two different
-- actor_ids both use the login "Copilot", and 74 actors changed login.
with events as (

    select actor_id, actor_login, created_at, event_id
    from {{ ref('stg_github__events') }}

),

current_login as (

    select actor_id, actor_login as current_login
    from events
    qualify row_number() over (partition by actor_id order by created_at desc, event_id desc) = 1

),

activity as (

    select
        actor_id,
        count(distinct actor_login) as login_count,
        min(created_at)             as first_seen_at,
        max(created_at)             as last_seen_at,
        count(*)                    as event_count
    from events
    group by actor_id

),

agents as (

    select cast(actor_id as bigint) as actor_id from {{ ref('ai_agent_accounts') }}

),

classified as (

    select
        a.actor_id,
        l.current_login,
        a.login_count,
        a.first_seen_at,
        a.last_seen_at,
        a.event_count,
        case
            when ag.actor_id is not null                                   then 'curated_ai_agent_list'
            when l.current_login like '%[bot]'                             then 'github_app_suffix'
            when regexp_matches(l.current_login, '(?i)[-_](ro)?bot$')
              or regexp_matches(l.current_login, '[a-z0-9]Bot$')           then 'name_heuristic'
            else 'default_human'
        end as classification_rule
    from activity as a
    inner join current_login as l using (actor_id)
    left join agents as ag using (actor_id)

)

select
    *,
    case classification_rule
        when 'curated_ai_agent_list' then 'ai_agent'
        when 'default_human'         then 'human'
        else 'bot'
    end as actor_type
from classified
