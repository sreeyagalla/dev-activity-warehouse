-- Actor dimension (grain: actor_id). Type 1: attributes reflect the latest
-- observed login; login_count records how many logins the actor used.
select
    actor_id,
    current_login,
    login_count,
    actor_type,
    classification_rule,
    first_seen_at,
    last_seen_at,
    event_count
from {{ ref('int_actors__classified') }}
