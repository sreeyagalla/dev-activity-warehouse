-- Completeness: every hour between the first and last requested hour must be
-- loaded or explicitly marked missing upstream. A failed load or an unrequested
-- hour inside the window is a pipeline bug and fails the build.
select hour_start, load_status
from {{ ref('dim_hours') }}
where load_status not in ('loaded', 'missing_upstream')
