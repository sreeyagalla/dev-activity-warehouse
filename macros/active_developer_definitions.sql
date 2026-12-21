{#-
    The single home of the "active developer" definitions. Every metric and
    report that counts active developers calls these macros, so a definition
    change is made once and applies everywhere.

    Expected input columns (one row per actor per period):
      actor_type              human | bot | ai_agent
      has_qualifying_activity at least one event whose type counts toward the canonical metric
      has_push_or_pr_opened   pushed commits or opened a pull request

    Definitions:
      active_actors_any_event  (A) any actor with any event, bots included
      active_humans_any_event  (B) humans with any event, stars and forks included
      active_code_shippers     (C) humans who pushed or opened a PR. Depends on
                                   PushEvent, which this feed captures only
                                   intermittently, so it swings with capture.
      active_developers        (canonical) humans with at least one qualifying
                                   collaboration event (PRs, reviews, issues,
                                   comments). See docs: metric_active_developers.
-#}

{% macro is_active_developer() -%}
    (actor_type = 'human' and has_qualifying_activity)
{%- endmacro %}

{% macro active_developer_measures() -%}
    count(*)                                                                 as active_actors_any_event,
    count(*) filter (where actor_type = 'human')                             as active_humans_any_event,
    count(*) filter (where actor_type = 'human' and has_push_or_pr_opened)   as active_code_shippers,
    count(*) filter (where {{ is_active_developer() }})                      as active_developers
{%- endmacro %}

{#- Puts each actor-period into exactly one bucket, so that
    active_actors_any_event = sum of all buckets and
    active_developers = the counted_active_developer bucket. -#}
{% macro active_developer_bucket() -%}
    case
        when actor_type = 'bot'           then 'excluded_bot'
        when actor_type = 'ai_agent'      then 'excluded_ai_agent'
        when not has_qualifying_activity  then 'excluded_no_qualifying_activity'
        else 'counted_active_developer'
    end
{%- endmacro %}
