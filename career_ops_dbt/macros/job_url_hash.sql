{#
    Deterministic key for a posting URL. Lowercased and stripped of trailing
    slashes so "…/jobs/1" and "…/jobs/1/" are the same job.
#}
{% macro job_url_hash(url_col) %}
    md5(regexp_replace(lower(trim({{ url_col }})), '/+$', ''))
{% endmacro %}
