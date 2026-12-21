-- The canonical active_developers metric may only count event types the feed
-- captures steadily. If upstream starts capturing one of them intermittently,
-- this fails and the definition has to be revisited, instead of the metric
-- silently starting to swing with capture.
select event_type, hourly_coverage, expected_coverage_if_steady, mean_events_per_hour
from {{ ref('rpt_event_type_capture_coverage') }}
where counts_toward_active_developer
  and is_intermittently_captured
