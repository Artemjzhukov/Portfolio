{% snapshot snp_job_status %}

{{
    config(
        target_schema='snapshots',
        unique_key='tracker_id',
        strategy='timestamp',
        updated_at='status_changed_at',
        invalidate_hard_deletes=true
    )
}}

-- SCD Type 2 over application status.
--
-- The tracker file only knows the status an application has RIGHT NOW; the
-- status_log keeps every transition. This snapshot turns "what is it now"
-- into "what was it on date X" - the question an interview timeline, a
-- response-latency number or a funnel chart actually asks.
--
-- Latest row per tracker_id only: dbt needs one row per key per run, and with
-- strategy='timestamp' the changed date becomes dbt_valid_from.

with latest as (

    select
        tracker_id,
        to_status                        as status,
        cast(changed_date as timestamp)  as status_changed_at
    from {{ ref('stg_status_log') }}
    qualify row_number() over (
        partition by tracker_id
        order by changed_date desc
    ) = 1

)

select tracker_id, status, status_changed_at from latest

{% endsnapshot %}
