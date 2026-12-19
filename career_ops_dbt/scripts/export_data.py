#!/usr/bin/env python3
"""Export the career-ops text files into the TSV inputs this dbt project reads.

The source pipeline keeps everything as human-readable text: a tab-separated
scan history, a Markdown tracker table, a tab-separated status ledger. dbt does
not care where the rows came from, so the only glue this project needs is a
script that turns them into three clean TSVs:

    data/scan_history.tsv   url, first_seen, portal, title, company, status, ...
    data/tracker.tsv        tracker_id, tracker_date, company, role, score, status, url
    data/status_log.tsv     tracker_id, changed_date, from_status, to_status, source

Anonymisation (on by default)
-----------------------------
This repository is public, so the committed sample is anonymised:

  * company names and slugs become stable pseudonyms ("co_1a2b3c"),
  * posting URLs keep only the ATS vendor's domain (the analytic dimension),
    never the employer that hosts it: a tenant subdomain such as
    "mayflower.recruitee.com" or "acme.wd5.myworkdayjobs.com" collapses to a
    vendor-level host, and a company's own careers domain (careers.acme.com)
    becomes "careers.example". Job boards and aggregators are not ATS vendors
    and collapse to "careers.example" too. The path is replaced by the
    pseudonym plus a hash of the original URL,
  * free-text notes are dropped entirely.

The URL rewrite is deterministic, so a tracker row and its scan-history row
still hash to the same `job_url_hash` and the join still works. Pass
--no-anonymize to export your own local copy as-is (never commit that).

Usage:
    python scripts/export_data.py --source ../../career-ops/data --out data
"""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path
from urllib.parse import urlparse

SCAN_COLUMNS = [
    "url", "first_seen", "portal", "title", "company", "status",
    "location", "fingerprint", "posted_at", "trust_score", "trust_flags",
    "normalized_company",
]

TRACKER_COLUMNS = ["tracker_id", "tracker_date", "company", "role", "score", "status", "url"]
STATUS_LOG_COLUMNS = ["tracker_id", "changed_date", "from_status", "to_status", "source"]

TRACKER_ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|")


def digest(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


# ATS vendor domains. The host is part of the anonymised URL only because
# `extract_ats` reads the vendor off it, so the subdomain, which is the
# employer on workday/recruitee/icims, is dropped on purpose.
#
# A job board is not an ATS vendor and does not belong here: its postings
# collapse to FALLBACK_HOST like any other non-ATS source, and `extract_ats`
# already classifies them as 'other'. self_check pins that for a board host.
VENDOR_HOSTS: list[tuple[str, str]] = [
    ("greenhouse.io", "boards.greenhouse.io"),
    ("lever.co", "jobs.lever.co"),
    ("ashbyhq.com", "jobs.ashbyhq.com"),
    ("smartrecruiters.com", "jobs.smartrecruiters.com"),
    ("myworkdayjobs.com", "myworkdayjobs.com"),
    ("workdayjobs.com", "myworkdayjobs.com"),
    ("recruitee.com", "recruitee.com"),
    ("workable.com", "workable.com"),
    ("bamboohr.com", "bamboohr.com"),
    ("icims.com", "icims.com"),
]
FALLBACK_HOST = "careers.example"


def anonymised_host(host: str) -> str:
    """Vendor-level host for an ATS URL, a neutral host for anything else."""
    lowered = host.lower()
    for suffix, vendor_host in VENDOR_HOSTS:
        if lowered == suffix or lowered.endswith("." + suffix):
            return vendor_host
    return FALLBACK_HOST


def self_check() -> None:
    """The vendor mapping is the load-bearing part of the anonymiser.

    A tenant subdomain carries the employer (usfoods.wd1.myworkdayjobs.com,
    mayflower.recruitee.com), a career page carries it in the domain, and
    `extract_ats` still needs the vendor readable off the host.
    """
    cases = {
        "boards.greenhouse.io": "boards.greenhouse.io",
        "job-boards.eu.greenhouse.io": "boards.greenhouse.io",
        "jobs.lever.co": "jobs.lever.co",
        "jobs.ashbyhq.com": "jobs.ashbyhq.com",
        "usfoods.wd1.myworkdayjobs.com": "myworkdayjobs.com",
        "mayflower.recruitee.com": "recruitee.com",
        "careers-en-nortal.icims.com": "icims.com",
        "careers.nebius.com": "careers.example",
        "www.adzuna.it": "careers.example",
        "solid.jobs": "careers.example",
    }
    for host, expected in cases.items():
        actual = anonymised_host(host)
        assert actual == expected, f"{host}: expected {expected}, got {actual}"
    print(f"self-check ok ({len(cases)} hosts)")


def read_tsv(path: Path) -> list[dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        cells = line.split("\t")
        cells += [""] * (len(header) - len(cells))
        rows.append(dict(zip(header, cells)))
    return rows


def write_tsv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    def clean(value: str) -> str:
        return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()

    out = ["\t".join(columns)]
    for row in rows:
        out.append("\t".join(clean(row.get(column, "")) for column in columns))
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def parse_tracker(path: Path) -> list[dict[str, str]]:
    """Read the markdown tracker table.

    Fields are taken from both ends: the first columns are fixed, the URL is
    last, and anything in between is the free-text notes column (which may
    itself contain the '|' the table is split on).
    """
    rows: list[dict[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not TRACKER_ROW_RE.match(line):
            continue
        parts = [part.strip() for part in line.strip().strip("|").split("|")]
        if len(parts) < 10:
            continue
        rows.append(
            {
                "tracker_id": parts[0],
                "tracker_date": parts[1],
                "company": parts[2],
                "role": parts[3],
                "score": parts[4],
                "status": parts[5].replace("**", ""),
                "url": parts[-1],
            }
        )
    return rows


def anonymize_scan_rows(rows: list[dict[str, str]]) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Return anonymised rows plus a map original url -> pseudonym."""
    url_to_pseudonym: dict[str, str] = {}
    out = []
    for row in rows:
        source_name = (row.get("normalized_company") or row.get("company") or "").lower()
        pseudonym = "co_" + digest(source_name)[:6]
        original_url = (row.get("url") or "").strip()
        url_to_pseudonym.setdefault(original_url, pseudonym)
        host = anonymised_host(urlparse(original_url).hostname or "")
        row = dict(row)
        row["company"] = pseudonym
        row["normalized_company"] = pseudonym
        row["url"] = f"https://{host}/{pseudonym}/jobs/{digest(original_url)[:10]}"
        out.append(row)
    return out, url_to_pseudonym


def anonymize_tracker_rows(
    rows: list[dict[str, str]], url_to_pseudonym: dict[str, str]
) -> list[dict[str, str]]:
    out = []
    for row in rows:
        original_url = (row.get("url") or "").strip()
        pseudonym = url_to_pseudonym.get(original_url) or (
            "co_" + digest((row.get("company") or "").lower())[:6]
        )
        row = dict(row)
        row["company"] = pseudonym
        if original_url:
            host = anonymised_host(urlparse(original_url).hostname or "")
            row["url"] = f"https://{host}/{pseudonym}/jobs/{digest(original_url)[:10]}"
        out.append(row)
    return out


def read_status_log(path: Path) -> list[dict[str, str]]:
    """The status ledger has no header: id, date, from, to, source[, note]."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        cells = line.split("\t") + ["", "", "", "", ""]
        rows.append(
            {
                "tracker_id": cells[0],
                "changed_date": cells[1],
                "from_status": cells[2],
                "to_status": cells[3],
                "source": cells[4],
            }
        )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Export career-ops text files to TSV")
    parser.add_argument("--source", help="career-ops data directory")
    parser.add_argument("--out", default="data", help="output directory for the TSVs")
    parser.add_argument(
        "--no-anonymize",
        action="store_true",
        help="export real company names and URLs (local use only, never commit)",
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="verify the host anonymiser and exit; needs no --source",
    )
    args = parser.parse_args()

    if args.self_check:
        self_check()
        return

    if not args.source:
        parser.error("--source is required unless --self-check is given")

    source = Path(args.source)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    scan_rows = read_tsv(source / "scan-history.tsv")
    tracker_rows = parse_tracker(source / "applications.md")
    log_path = source / "status-log.tsv"
    log_rows = read_status_log(log_path) if log_path.exists() else []

    if not args.no_anonymize:
        scan_rows, url_to_pseudonym = anonymize_scan_rows(scan_rows)
        tracker_rows = anonymize_tracker_rows(tracker_rows, url_to_pseudonym)

    write_tsv(out_dir / "scan_history.tsv", SCAN_COLUMNS, scan_rows)
    write_tsv(out_dir / "tracker.tsv", TRACKER_COLUMNS, tracker_rows)
    write_tsv(out_dir / "status_log.tsv", STATUS_LOG_COLUMNS, log_rows)

    print(f"scan_history.tsv  {len(scan_rows):>4} rows")
    print(f"tracker.tsv       {len(tracker_rows):>4} rows")
    print(f"status_log.tsv    {len(log_rows):>4} rows")
    print("anonymised" if not args.no_anonymize else "NOT anonymised - local use only")


if __name__ == "__main__":
    main()
