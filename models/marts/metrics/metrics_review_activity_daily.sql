-- Code review activity per day by reviewer type (grain: date_day + actor_type).
-- Shows how much review activity comes from AI agents, bots and humans.
-- "AI agent" means on the curated list (seeds/ai_agent_accounts.csv), so the
-- ai_agent share is a lower bound: unlisted self-hosted agent apps count as bot.
-- Only PullRequestReviewEvent is counted: PullRequestReviewCommentEvent is
-- captured intermittently in this feed (see rpt_event_type_capture_coverage).
with reviews as (

    select f.event_date, f.actor_id, f.pr_id, a.actor_type
    from {{ ref('fct_events') }} as f
    inner join {{ ref('dim_actors') }} as a using (actor_id)
    where f.event_type = 'PullRequestReviewEvent'

),

daily as (

    select
        event_date                as date_day,
        actor_type,
        count(*)                  as review_events,
        count(distinct actor_id)  as distinct_reviewers,
        count(distinct pr_id)     as distinct_prs_reviewed
    from reviews
    group by all

)

select
    *,
    round(review_events / sum(review_events) over (partition by date_day), 6) as share_of_review_events
from daily
