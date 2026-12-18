-- Exactly one row per job_url_hash.
--
-- A URL can be seen by more than one scan run, so the staging table keeps
-- every sighting; this model collapses them. When two rows disagree about
-- what the scan did with the URL, the most recent sighting wins, and on the
-- same date the friendlier status wins ('added' over 'skipped_*'), because a
-- posting that was accepted once was genuinely a candidate.

select
    job_url_hash,
    job_url,
    company_slug,
    company_name,
    ats_platform,
    portal,
    job_title_raw,
    {{ normalize_title('job_title_raw') }} as title_normalized,
    scan_status,
    location,
    first_seen_date,
    posted_at_date,
    job_fingerprint
from {{ ref('stg_scan_history') }}
qualify row_number() over (
    partition by job_url_hash
    order by first_seen_date desc, scan_status asc
) = 1
