-- Event type dimension (grain: event_type), from the business-owned
-- seeds/event_types.csv. A new upstream event type that is not in the seed
-- fails the fct_events -> dim_event_types relationships test, so it cannot
-- slip into metrics unclassified.
select
    event_type,
    event_category,
    cast(counts_toward_active_developer as boolean) as counts_toward_active_developer,
    description
from {{ ref('event_types') }}
