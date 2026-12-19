# career-ops-dbt: a warehouse over a text-file job pipeline

A small dbt project (dbt + DuckDB) that turns the plain-text output of my
job-search pipeline into a proper star schema: staging → intermediate → marts,
with a snapshot over application status, unit tests, and SQL lint in CI.

The input is not a database. It is a tab-separated scan history and a Markdown
table, both of which I can open in an editor. dbt reads them directly through
`sources` with `external_location`, so the lineage graph starts at a file that a
human can diff.

The pipeline that produces those files (the zero-token ATS scanner, the board
audit, the tracker setter) is in
[agentic-analytics-pipeline](https://github.com/Artemjzhukov/agentic-analytics-pipeline):
Node.js orchestration over the same text layer, this project is the SQL modelling
layer on top of it.

```
data/scan_history.tsv ─┐
data/tracker.tsv ──────┼─▶ staging (stg_*) ─▶ intermediate (int_*) ─▶ marts ─┐
data/status_log.tsv ───┘                                           │          ├─▶ dim_company
                                                                   │          ├─▶ fct_jobs_incremental
                                                                   │          ├─▶ fct_funnel_daily
                                                                   │          └─▶ fct_job_reposts
                                                                   └──────────▶ snapshots.snp_job_status (SCD2)
```

## Models

| Layer | Model | Grain | What it answers |
|-------|-------|-------|-----------------|
| staging | `stg_scan_history` | one scan sighting | typed columns, `job_url_hash`, ATS vendor parsed from the URL |
| staging | `stg_tracker` | one evaluated vacancy | score parsed out of `"4.2/5"` (backfill sentinel → NULL) |
| staging | `stg_status_log` | one status transition | the history the tracker itself does not keep |
| intermediate | `int_jobs_deduped` | one `job_url_hash` | every sighting collapsed to one row, latest wins |
| intermediate | `int_funnel_joined` | one tracker row | tracker ⋈ scan on the URL hash, with `matched_to_scan` |
| mart | `dim_company` | one company | postings scanned, titles seen, applications, yield |
| mart | `fct_jobs_incremental` | one posting | incremental load, no window functions |
| mart | `fct_funnel_daily` | one day | scanned → evaluated → applied, with running totals |
| mart | `fct_job_reposts` | one company × title | repost flag needing 2+ URLs **and** 2+ scan dates |
| snapshot | `snp_job_status` | one tracker id | SCD Type 2: what the status was on date X |

## Decisions worth reading

**`sources`, not seeds.** The TSVs are read in place via
`meta.external_location`. A seed would copy the data into the repo and make dbt
the owner of the data; a source keeps the text file authoritative and puts a
real source in the lineage graph.

**One deterministic key: `job_url_hash`.** md5 of the lowercased URL with
trailing slashes stripped. The pipeline itself de-duplicates on it, the funnel
joins on it, and the incremental model's `unique_key` is it, so the same
identity is used everywhere instead of three near-matches.

**Title normalisation that does not eat the role.** `normalize_title` drops
seniority words (`Senior`, `Jr.`, `Lead`, `Mid-level`…), cleans up the
punctuation they leave behind and collapses whitespace. It deliberately does not
truncate after a comma: "Data Engineer, Payments" and "Data Engineer, Fraud"
are different roles, and the tempting one-liner merges them into one. A unit
test pins that.

**The incremental model has no window functions.** A flag computed with a
window only ever sees the slice being inserted, which is how a flag ends up
quietly wrong. `fct_jobs_incremental` is plain rows; `fct_job_reposts` is a
full-rebuild table that computes its window over the whole history.

**A repost needs two signals, not one.** An employer that opens one req per city
produces one URL per city. Counting URLs alone flags every multi-city opening.
`fct_job_reposts` requires ≥2 distinct URLs *and* ≥2 distinct scan dates, and a
unit test feeds it two URLs on the same date (two cities) and two URLs on two
dates (a repost) to prove it tells them apart.

**Unit tests instead of a warehouse.** Two `unit_tests` (dbt ≥ 1.8) run inside
`dbt build`: one exercises the `normalize_title` macro through
`int_jobs_deduped`, one exercises the repost threshold. No seed data, no mocks
of the thing being tested: the mock is the input ref, the assertion is the
model's own output.

**Honest join coverage.** `int_funnel_joined` keeps `matched_to_scan` as a
column rather than assuming the join is complete: part of the pipeline was
sourced by hand, and those rows keep their tracker data with NULLs on the scan
side so the funnel never loses an application to an inner join.

## Quickstart

```bash
uv sync
uv run dbt deps --profiles-dir .
uv run dbt build --profiles-dir .          # models + snapshot + 21 data tests + 2 unit tests
uv run dbt docs generate --profiles-dir .  # lineage graph
uv run dbt docs serve --profiles-dir . --port 8081
```

`make sync` re-exports the TSVs from a local career-ops checkout
(`../../career-ops/data` by default), `make lint` runs sqlfluff with the dbt
templater, `make unit` runs just the unit tests.

CI (`.github/workflows/career-ops-dbt-ci.yml`) runs `dbt build --target ci`
against an in-memory DuckDB plus `sqlfluff lint` on every push that touches
this folder.

## What this dataset says

The committed sample is my real pipeline, anonymised: 385 scanned postings across
233 companies, plus a status ledger of 36 transitions:

- **Boards:** greenhouse 124 postings / 94 companies, company career pages and job
  boards (`other`) 116 / 58, ashby 58 / 35, lever 37 / 20, workday 32 / 21, the
  rest long-tail vendors.
- **Funnel:** `fct_funnel_daily` builds scanned → evaluated → applied over 27
  active days, 381 postings accepted by the scanner, with running totals
  (`applications_submitted_cum`).
- **Join coverage:** 18 of 36 tracker rows trace back to a scanned posting URL.
  The other half came from manual sourcing, which is why the join is a left join
  with an explicit flag rather than a silent assumption.
- **Reposts:** 0 of 354 company × title identities meet the two-signal bar,
  which matches the pipeline's own repost detector on the same history. The
  two-signal rule is what keeps multi-city openings from reading as reposts.

## Data and privacy

The committed TSVs are produced by `scripts/export_data.py`, which:

- replaces company names with stable pseudonyms (`co_1a2b3c`),
- rewrites posting URLs to keep only the ATS vendor's domain and replace the
  path with the pseudonym plus a URL hash. A tenant subdomain that names the
  employer (`usfoods.wd1.myworkdayjobs.com`, `mayflower.recruitee.com`)
  collapses to the vendor host, a company's own careers domain
  (`careers.nebius.com`) becomes `careers.example`, and a job board is not an
  ATS vendor, so it collapses to `careers.example` as well,
- drops free-text notes entirely.

The vendor is kept because it is an analytic dimension: `extract_ats` reads it
off the host, and the ATS mix is one of the questions this project answers.
`scripts/export_data.py --self-check` pins the host mapping, including the
job-board case: a board collapses to `careers.example` like any other non-ATS
source.

The rewrite is deterministic, so a tracker row and its scan-history row still
hash to the same `job_url_hash` and the join still works. `--no-anonymize`
exports a local copy as-is; that output must never be committed.

## Limits

Small sample: 385 postings over ~3 months is enough to demonstrate the
modelling, not to draw market conclusions. `application_yield` is a diagnostic,
not a rating: a high ratio on tiny volume is not a good board. The repost
threshold is a pair of counts, not a fraud detector.
