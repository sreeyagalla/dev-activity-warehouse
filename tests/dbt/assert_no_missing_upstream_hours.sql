{{ config(severity='warn') }}
-- Completeness (warning): hours GH Archive did not publish. Not a pipeline bug,
-- but every metric for these hours is undercounted, so make them visible.
select hour_start, load_status
from {{ ref('dim_hours') }}
where load_status = 'missing_upstream'
