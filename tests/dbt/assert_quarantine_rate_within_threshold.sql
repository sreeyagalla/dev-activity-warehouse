-- Source contract monitor: if the contract rejects more than
-- max_quarantine_rate of an hour's records, upstream has probably changed shape
-- and the build fails rather than publishing undercounted metrics.
select source_hour, rows_read, rows_quarantined,
       rows_quarantined / nullif(rows_read, 0) as quarantine_rate
from {{ ref('stg_github__load_manifest') }}
where load_status = 'loaded'
  and rows_quarantined > {{ var('max_quarantine_rate') }} * rows_read
