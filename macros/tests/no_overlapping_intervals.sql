{#- Type 2 history check: within each partition, validity windows
    [lower, upper) must not overlap, and each window must end exactly where the
    next one starts. A null upper bound means "still current". -#}
{% test no_overlapping_intervals(model, partition_by, lower_bound_column, upper_bound_column) %}
with ordered as (
    select
        {{ partition_by }} as partition_key,
        {{ lower_bound_column }} as lower_bound,
        {{ upper_bound_column }} as upper_bound,
        lead({{ lower_bound_column }}) over (
            partition by {{ partition_by }} order by {{ lower_bound_column }}
        ) as next_lower_bound
    from {{ model }}
)
select *
from ordered
where
    -- a window must not end before it starts
    (upper_bound is not null and upper_bound < lower_bound)
    -- an open (current) window must be the last one
    or (upper_bound is null and next_lower_bound is not null)
    -- a closed window must hand off exactly to the next one (no gap or overlap)
    or (upper_bound is not null and next_lower_bound is distinct from upper_bound)
{% endtest %}
