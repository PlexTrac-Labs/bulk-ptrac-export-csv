# bulk-ptrac-export-csv
Exports every finding across all clients (or a single client) and reports in a PlexTrac instance to a single CSV file.

Based on [bulk-ptrac-export](https://github.com/PlexTrac-Labs/bulk-ptrac-export). Each report is still pulled through the PTRAC export endpoint, but the findings are flattened into CSV rows in memory instead of being saved as `.ptrac` files.

# Output
One CSV is written to `exported-csvs/findings_export_<timestamp>.csv` (UTF-8 with BOM so it opens cleanly in Excel).

There is **one row per finding per affected asset**. A finding on 3 assets produces 3 rows; a finding with no assets produces 1 row with a blank Asset. To count unique findings, de-duplicate on `Client` + `Report` + `Finding ID` (PlexTrac derives the finding ID from the title, so the same ID can appear in more than one report).

| Column | Source |
|---|---|
| Client | client name |
| Asset | affected asset name |
| Finding ID | `flaw_id` |
| Finding Title | `title` |
| Report | `report_name` |
| Severity | `severity` |
| Status | finding `status` |
| Asset Status | status of the finding on that asset |
| Assignee | `assignedTo` |
| Date Reported (UTC) | `reportedAt` (falls back to `createdAt`) |
| Closed Date (UTC) | `closedAt` |
| SLA | name of the SLA benchmark applied |
| SLA Days To Close | that SLA's days to close |
| Time to SLA | open: `12 days and 3 hours remaining` / `4 days overdue`; closed: `closed 2 days before deadline` / `closed 5 days late` |
| Days to SLA | numeric version of Time to SLA in days, for sorting/filtering (negative = past the deadline) |
| SLA State | `Within SLA`, `Exceeded SLA`, `Closed Within SLA`, `Closed After SLA`, `Closed (no close date)`, or `No SLA` (no enabled SLA covers the finding) |

## How Time to SLA is calculated
PlexTrac does not store Time to SLA on the finding; it calculates it on the fly. This script loads the tenant's SLA benchmarks (`GET /api/v2/sla/benchmarks`) and applies the same logic as the platform:
- an SLA applies if it is enabled, the finding's severity is one of its severities, and its finding tags / asset tags / asset criticality filters match (empty filter = matches anything)
- if several SLAs apply, the one with the fewest days to close is used
- Time to SLA = days to close − (closed date, or now if open, − created date)

The platform shows exceeded SLAs as e.g. `-4 days`; the CSV says `4 days overdue` instead, because Excel treats a cell starting with `-` as a formula. Findings marked Closed without a close date (older data) get `Closed (no close date)` rather than a time counted up to today. The SLA benchmarks in use, and any severities with no SLA, are printed at the start of the run.

The user running the script needs permission to view SLA benchmarks. If they cannot be loaded the SLA columns are left blank and the rest of the export still runs.

# Requirements
- [Python 3+](https://www.python.org/downloads/)
- [pip](https://pip.pypa.io/en/stable/installation/)
- [pipenv](https://pipenv.pypa.io/en/latest/install/)

# Installing
```bash
git clone https://github.com/PlexTrac-Labs/bulk-ptrac-export-csv.git
cd bulk-ptrac-export-csv
pipenv install
```
No pipenv? A plain virtual environment works too:
```bash
python3 -m venv .venv
.venv/bin/pip install requests pyyaml
```

# Usage
```bash
pipenv run python main.py      # or: .venv/bin/python main.py
```

# Config
You can add the following values to `config.yaml`. If a value is not set, you will be prompted to enter it when the script runs.

- PlexTrac Top Level Domain e.g. https://yourapp.plextrac.com
- Username
- Password
- MFA Token (if enabled)
- Client Name (optional) - set it to export a single client. Exact name match (case-insensitive) first, then a partial match; if that is ambiguous or finds nothing you are asked to pick from a list. Leave blank and the script asks whether to export **all** clients or pick a **single** one - handy for a test run.
- Max Reports (optional) - stop after this many reports in total across the run. Leave blank and the script asks; press Enter at the prompt for all reports.

# Notes
- Every report is exported through the PTRAC endpoint, which includes evidence and exhibits, so large instances can take a while.
- Text cells that start with `=`, `+`, `-` or `@` are prefixed with `'` so spreadsheet apps do not run them as formulas.
- If a report fails to export (e.g. corrupted data returning a 502) it is skipped and listed at the end of the run.
