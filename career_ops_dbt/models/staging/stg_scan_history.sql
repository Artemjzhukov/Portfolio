with source as (

    select * from {{ source('career_ops', 'scan_history') }}

),

typed as (

    select
        trim(url) as job_url,
        cast(first_seen as date) as first_seen_date,
        try_cast(posted_at as date) as posted_at_date,
        lower(trim(portal)) as portal,
        trim(title) as job_title_raw,
        trim(company) as company_name,
        lower(trim(coalesce(nullif(trim(normalized_company), ''), company))) as company_slug,
        lower(trim(status)) as scan_status,
        coalesce(nullif(trim(location), ''), 'unknown') as location,
        nullif(trim(fingerprint), '') as job_fingerprint
    from source
    where nullif(trim(url), '') is not null

)

select
    job_url,
    first_seen_date,
    posted_at_date,
    portal,
    job_title_raw,
    company_name,
    company_slug,
    scan_status,
    location,
    job_fingerprint,
    {{ job_url_hash('job_url') }} as job_url_hash,
    {{ extract_ats('job_url') }} as ats_platform
from typed
