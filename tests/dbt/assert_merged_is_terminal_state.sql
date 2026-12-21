-- Business rule: a merged pull request cannot change state again. Returns any
-- state recorded after a merge.
with merges as (

    select pr_id, min(valid_from) as merged_from
    from {{ ref('fct_pull_request_state_history') }}
    where state = 'merged'
    group by pr_id

)

select h.*
from {{ ref('fct_pull_request_state_history') }} as h
inner join merges as m using (pr_id)
where h.valid_from > m.merged_from
