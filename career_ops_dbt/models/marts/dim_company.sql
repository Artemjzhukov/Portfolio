-- One row per company: what the scanner saw there and what came of it.
--
-- `application_yield` is the honest answer to "is this board worth scanning?"
-- — applications that exist in the tracker divided by postings scanned. It is
-- NULL, not 0, for a company with no postings (a division nobody should see).

with jobs as (

    select * from {{ ref('int_jobs_deduped') }}

),

tracked as (

    select
        job_url_hash,
        count(*) as tracker_rows,
        count_if(status in ('applied', 'interview', 'offer', 'hired')) as applied_rows
    from {{ ref('stg_tracker') }}
    where job_url_hash is not null
    group by 1

),

agg as (

    select
        j.company_slug,
        arg_max(j.company_name, j.first_seen_date) as company_name,
        arg_max(j.ats_platform, j.first_seen_date) as ats_platform,
        min(j.first_seen_date) as first_seen_date,
        max(j.first_seen_date) as last_seen_date,
        count(*) as jobs_scanned,
        count(distinct j.title_normalized) as distinct_titles,
        count(distinct j.location) as distinct_locations,
        count(t.job_url_hash) as tracked_rows,
        coalesce(sum(t.applied_rows), 0) as applied_rows
    from jobs as j
    left join tracked as t
        on j.job_url_hash = t.job_url_hash
    group by 1

)

select
    company_slug,
    company_name,
    ats_platform,
    first_seen_date,
    last_seen_date,
    cast(jobs_scanned as integer) as jobs_scanned,
    cast(distinct_titles as integer) as distinct_titles,
    cast(distinct_locations as integer) as distinct_locations,
    cast(tracked_rows as integer) as tracked_rows,
    cast(applied_rows as integer) as applied_rows,
    round(cast(applied_rows as double) / nullif(jobs_scanned, 0), 4) as application_yield
from agg
