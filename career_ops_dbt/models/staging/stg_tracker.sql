with source as (

    select * from {{ source('career_ops', 'tracker') }}

),

typed as (

    select
        cast(tracker_id as integer) as tracker_id,
        cast(tracker_date as date) as tracker_date,
        trim(company) as company,
        trim(role) as role_title,
        -- the tracker stores "4.2/5"; the backfill sentinel is "—" or "N/A",
        -- which try_cast turns into NULL instead of failing the build
        try_cast(split_part(trim(score), '/', 1) as double) as match_score,
        lower(trim(status)) as status,
        nullif(trim(url), '') as job_url
    from source
    where nullif(trim(cast(tracker_id as varchar)), '') is not null

)

select
    tracker_id,
    tracker_date,
    company,
    role_title,
    {{ normalize_title('role_title') }} as title_normalized,
    match_score,
    case
        when match_score is null then null
        when match_score >= 4.0 then true
        else false
    end as is_strong_fit,
    status,
    job_url,
    case
        when job_url is null then null
        else {{ job_url_hash('job_url') }}
    end as job_url_hash
from typed
