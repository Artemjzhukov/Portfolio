-- Daily funnel: scanned -> evaluated -> applied, one row per calendar day the
-- pipeline did anything.
--
-- Every stage is counted on its own date (scan date, tracker date, first
-- Applied transition), so the columns are activity, not cohort retention.
-- Cumulative columns are therefore plain running totals — no window flag that
-- claims more than the data supports.

with scanned as (

    select
        first_seen_date as day,
        count(*) as jobs_scanned
    from {{ ref('int_jobs_deduped') }}
    where scan_status = 'added'
    group by 1

),

skipped as (

    select
        first_seen_date as day,
        count(*) as jobs_skipped
    from {{ ref('int_jobs_deduped') }}
    where scan_status <> 'added'
    group by 1

),

evaluated as (

    select
        tracker_date as day,
        count(*) as jobs_evaluated,
        count_if(is_strong_fit) as jobs_scored_4_plus
    from {{ ref('stg_tracker') }}
    group by 1

),

applied as (

    select
        first_applied_date as day,
        count(*) as applications_submitted
    from {{ ref('int_funnel_joined') }}
    where first_applied_date is not null
    group by 1

),

days as (

    select day from scanned
    union
    select day from skipped
    union
    select day from evaluated
    union
    select day from applied

)

select
    d.day,
    coalesce(s.jobs_scanned, 0) as jobs_scanned,
    coalesce(k.jobs_skipped, 0) as jobs_skipped,
    coalesce(e.jobs_evaluated, 0) as jobs_evaluated,
    coalesce(e.jobs_scored_4_plus, 0) as jobs_scored_4_plus,
    coalesce(a.applications_submitted, 0) as applications_submitted,
    sum(coalesce(s.jobs_scanned, 0)) over (
        order by d.day rows between unbounded preceding and current row
    ) as jobs_scanned_cum,
    sum(coalesce(e.jobs_evaluated, 0)) over (
        order by d.day rows between unbounded preceding and current row
    ) as jobs_evaluated_cum,
    sum(coalesce(a.applications_submitted, 0)) over (
        order by d.day rows between unbounded preceding and current row
    ) as applications_submitted_cum
from days as d
left join scanned as s on d.day = s.day
left join skipped as k on d.day = k.day
left join evaluated as e on d.day = e.day
left join applied as a on d.day = a.day
order by 1
