-- One row per requested source hour (grain: source_hour).
select
    source_hour,
    source_file,
    status as load_status,
    http_status,
    error as load_error,
    rows_read,
    rows_accepted,
    rows_quarantined,
    contract_version,
    _loaded_at
from {{ source('github_archive', 'load_manifest') }}
