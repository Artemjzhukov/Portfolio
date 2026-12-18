with source as (

    select * from {{ source('career_ops', 'status_log') }}

)

select
    cast(tracker_id as integer) as tracker_id,
    cast(changed_date as date) as changed_date,
    lower(trim(from_status)) as from_status,
    lower(trim(to_status)) as to_status,
    lower(trim(source)) as change_source
from source
where
    nullif(trim(cast(tracker_id as varchar)), '') is not null
    and nullif(trim(to_status), '') is not null
