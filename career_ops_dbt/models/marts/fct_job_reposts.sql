-- Repost detection: the "same" role advertised again and again.
--
-- The repo's own tooling learned this the hard way: an employer that opens one
-- req per city produces a url per city, so counting urls alone flags every
-- multi-city opening as a repost. A role is only called reposted here when
-- BOTH hold, which is why the threshold is a pair of counts and not a flag on
-- a single posting:
--
--   * >= 2 distinct posting URLs, and
--   * >= 2 distinct scan dates.
--
-- Rebuilt in full every run (materialized table, no incremental): this is a
-- window over the whole history, and the incremental fact must not carry it.

select
    company_slug,
    title_normalized,
    count(distinct job_url) as distinct_urls,
    count(distinct first_seen_date) as distinct_scan_dates,
    min(first_seen_date) as first_seen_date,
    max(first_seen_date) as last_seen_date,
    (
        count(distinct job_url) >= {{ var('repost_min_urls') }}
        and count(distinct first_seen_date) >= {{ var('repost_min_dates') }}
    ) as is_reposted
from {{ ref('int_jobs_deduped') }}
group by 1, 2
