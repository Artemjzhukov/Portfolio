-- Joins the two halves of the story: what the scanner saw, and what the
-- candidate did about it.
--
-- The join key is the posting URL hash — the same deterministic key the
-- pipeline itself uses to de-duplicate. Not every tracker row has one that
-- appears in scan_history: part of the pipeline was sourced by hand or by
-- web search, which is why `matched_to_scan` is a column and not an
-- assumption. Rows that do not match keep their tracker data and get NULLs
-- on the scan side, so the funnel never loses an application to a join.

with tracker as (

    select * from {{ ref('stg_tracker') }}

),

scanned as (

    select * from {{ ref('int_jobs_deduped') }}

),

applied as (

    select
        tracker_id,
        min(changed_date) as first_applied_date
    from {{ ref('stg_status_log') }}
    where to_status = 'applied'
    group by 1

)

select
    t.tracker_id,
    t.tracker_date,
    t.company,
    t.role_title,
    t.title_normalized,
    t.match_score,
    t.is_strong_fit,
    t.status,
    t.job_url_hash,
    s.job_title_raw as scanned_job_title,
    s.ats_platform,
    s.scan_status,
    s.first_seen_date as scanned_first_seen_date,
    a.first_applied_date,
    s.job_url_hash is not null as matched_to_scan
from tracker as t
left join scanned as s
    on t.job_url_hash = s.job_url_hash
left join applied as a
    on t.tracker_id = a.tracker_id
