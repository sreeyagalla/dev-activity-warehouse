-- Daily active developers under each competing definition (grain: date_day).
-- active_developers is the canonical company metric. The other columns stay
-- so teams can see how their old number relates to it.
select
    event_date as date_day,
    {{ active_developer_measures() }}
from {{ ref('fct_actor_daily_activity') }}
group by event_date
