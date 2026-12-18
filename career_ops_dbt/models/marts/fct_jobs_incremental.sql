{{
    config(
        materialized='incremental',
        unique_key='job_url_hash',
        incremental_strategy='delete+insert',
        on_schema_change='sync_all_columns'
    )
}}

-- Incremental fact of scanned postings: one row per posting, rows appended as
-- scans happen.
--
-- Deliberately free of window functions. A flag like "reposted per city" is
-- computed over the whole table, and a window inside an incremental model
-- would only ever see the slice being inserted — which is how a flag ends up
-- silently wrong. That logic lives in fct_job_reposts, which is rebuilt from
-- scratch every run.

select
    job_url_hash,
    job_url,
    company_slug,
    company_name,
    ats_platform,
    portal,
    job_title_raw,
    title_normalized,
    scan_status,
    location,
    first_seen_date,
    posted_at_date
from {{ ref('int_jobs_deduped') }}
{% if is_incremental() %}
where first_seen_date >= (select max(first_seen_date) from {{ this }})  -- noqa: LT02,RF02
{% endif %}
