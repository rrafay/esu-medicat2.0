# ONESIS → Medicat

A Python integration for Linux that reads ONESIS Oracle tables, generates the Medicat eligibility file, validates its contents, and optionally delivers it over SFTP.

**The current implementation is in [`onesis-linux/`](onesis-linux/).** Root-level Python and SQL files are earlier migration implementations and references. Use `onesis-linux/medicat.py` for new runs.

## Status

**Live export validated; production cutover pending.**

The December 1, 2026 comparison against production showed:

| Check | Result |
| --- | --- |
| Population | Same 5,997 IDs, same order, no missing or duplicate IDs |
| Exact record matches | 5,992 of 5,997 (99.92%) |
| Email addresses | All match after the preferred-email update |
| Birth dates, sex, phones and class standings | All match |
| File structure | 43 fields per record; matching line endings |
| Local tests | 14 passing tests with synthetic data and mocked services |

Five records still differ in names, middle initials or address/ZIP fields. Address inspection supports the new selections, including a later source update, but legacy ZIP behavior is not fully explained. Name and middle-initial differences remain under review. Counts describe one comparison, not a fixed production target.

SFTP delivery, Medicat acceptance, notifications and unattended scheduling still require operational verification before replacing the existing scheduled job.

## Architecture

```text
ONESIS Oracle base tables
    → Plain SQL in a read-only transaction
    → Python class calculation, formatting and validation
    → ESU_MEDICAT.txt + status.json + application log
    → Optional SFTP delivery → size confirmation → local archive
    → Optional outcome notification
```

The current runtime has no dependency on MFRAME, application views, stored procedures, SQL*Plus, WinSCP or Integration Designer. It uses python-oracledb Thin mode. SQL built-ins and SYS.DUAL are used; class standing is calculated in Python.

## Requirements

- Linux with Python 3.9 or newer; the target environment is RHEL 9.7.
- ONESIS Oracle connectivity and SELECT access to the required tables.
- Medicat SFTP connectivity when delivery is enabled.
- SMTP relay access when notifications are enabled.
- Dependencies pinned in [`requirements.txt`](onesis-linux/requirements.txt).

Linux file locking is required by the runner. Oracle Client libraries and `tnsnames.ora` are not required for this connection configuration.

## Quick start

From the project directory:

```bash
cd onesis-linux
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m unittest -v test_medicat.py

export ONESIS_USER='your_onesis_username'
export ONESIS_HOST='your-oracle-host'
export ONESIS_PORT='8000'
export ONESIS_SID='PROD'
export MEDICAT_ROOT="$HOME/medicat-output"

python medicat.py --check-db
python medicat.py --export-only
```

Run directly in an interactive terminal. The program prompts for the password when ONESIS_PASSWORD is not set. Export-only reads live data and writes a local file; it is not a simulation. It never uploads or emails.

## Configuration

| Variable | Purpose |
| --- | --- |
| `ONESIS_USER` | Database username; prompted interactively if missing |
| `ONESIS_PASSWORD` | Database password; securely prompted interactively if missing |
| `ONESIS_HOST`, `ONESIS_PORT`, `ONESIS_SID` | Oracle connection settings; SID rather than service name |
| `MEDICAT_ROOT` | Output directory; defaults to `onesis-linux/output` |
| `MEDICAT_USER`, `MEDICAT_PASSWORD` | SFTP credentials; password prompted when needed |
| `MEDICAT_SMTP_HOST`, `MEDICAT_SMTP_PORT` | Notification relay |
| `MEDICAT_MAIL_FROM`, `MEDICAT_MAIL_TO` | Notification sender and recipient |

The implementation retains institution-specific connection, username and mail defaults. Set environment variables explicitly for deployment. The SFTP host and pinned host key are configured in the source. No automatic `.env` loading is implemented.

Use an approved secret mechanism for unattended runs. Do not put passwords into code or commit credential files.

## Usage

Run from `onesis-linux/` with its virtual environment active:

| Command | Behavior |
| --- | --- |
| `python medicat.py --check-db` | Check database connectivity without exporting |
| `python medicat.py --export-only` | Generate and validate a local export |
| `python medicat.py --check-sftp` | Check SFTP login and host key without uploading |
| `python medicat.py --upload` | Generate, validate, upload and archive |
| `python medicat.py --upload --notify` | Same operation plus outcome notification |

No mode is selected by default. `--notify` is allowed only with `--upload`. Use `--min-records N` for an agreed minimum count; the default is 1.

Upload writes `esu_medicat.txt` in the SFTP account's default directory and can overwrite the existing remote file. Use export-only for comparisons.

## Selection rules

- **Population:** institution `003320`, configured Medicat terms, qualifying enrollment status and at least one included registration.
- **Student record:** latest effective record at or before the export term.
- **Email:** active, nonblank EMP and UNIV records. Preferred (`Y`) ranks first across both types. Ties use EMP before UNIV, then latest activity and highest surrogate ID. No domain priority or personal-email fallback.
- **Address:** GTVSDAX ENRLADDR hierarchy; verified configuration is MA then PR. Active, currently effective records rank by start date, sequence and surrogate ID.
- **Phones:** primary phones linked to selected STDNADDR address slots. The second phone is not automatically a CELL-type number.
- **Class:** earned credits, effective attributes and class rules evaluated in Python.

EMP email type does not prove current employment. Employee tables are not part of runtime selection. Employees who meet enrollment eligibility remain included; this is not an independent export of all employees.

## Database dependencies

| Schema | Tables | Purpose |
| --- | --- | --- |
| SATURN | SRBRICC | Medicat terms |
| SATURN | SFBETRM, STVESTS, SFRSTCR, STVRSTS | Enrollment and registration |
| SATURN | SPRIDEN, SPBPERS, SGBSTDN | Identity and demographics |
| SATURN | SPRADDR, SPRTELE | Addresses and phones |
| GENERAL | GTVSDAX, GOREMAL | Address priorities and email |
| SATURN | SHRTGPA, SGRSATT, SGRCLSR, SGRCATT | Credits and class standing |

All application queries read base tables. SYS.DUAL supplies the database date. The job does not modify database records.

## Output

The file is UTF-8 without BOM, with CRLF line endings, 43 pipe-separated fields and no header. Reserved positions remain empty. See the [field specification](onesis-linux/README.md#file-specification).

```text
MEDICAT_ROOT/
├── job.lock
├── log/<run-id>.log
├── runs/<run-id>/
│   ├── status.json
│   └── ESU_MEDICAT.txt
└── previous/esu_medicat_<run-id>.txt
```

Validation rejects duplicate IDs, missing required records, invalid delimiters, selected field-width violations, missing/future birth dates, obvious masking patterns and insufficient counts. It does not detect every masking pattern. Failed exports may leave `.partial` files.

Confirmed uploads are archived locally. Remote size confirmation does not prove Medicat imported the file. Failed uploads retain the local export; an interrupted transfer may have an uncertain remote outcome. Inspect the stage and remote file before retrying. There is no automatic retry or retention cleanup.

| Exit code | Meaning |
| --- | --- |
| 0 | Requested operation completed |
| 1 | Job failure; inspect logs and status before retrying |
| 2 | Processing succeeded but notification failed; do not repeat delivery |

## Tests and comparison

```bash
python -m unittest -v test_medicat.py
python compare_exports.py /secure/path/production.txt /secure/path/generated.txt \
  --output /secure/path/comparison_summary.json \
  --details /secure/path/comparison_differences.csv
```

Tests cover formatting, validation, preferred-email selection, UNIV fallback, class-rule ambiguity, upload failures and notification failures. The email-query test runs selection logic on synthetic SQLite data; it is not an Oracle integration test.

The comparison matches records by ID and reports field differences. The optional details CSV contains identifiers and field values. Keep it and the input exports outside the repository.

## Production cutover

1. Review remaining differences and compare additional export cycles.
2. Verify SFTP login, an authorized upload and Medicat acceptance.
3. Verify notifications if enabled.
4. Test unattended execution under the intended service account.
5. Configure credentials, private output permissions, minimum record count, monitoring and retention.
6. Disable the old uploader when enabling the new schedule, with a rollback path.

The Linux lock prevents overlapping runs using the same output root. It does not coordinate with the legacy job or another output root. Avoid blind scheduler retries after uncertain delivery or notification-only failures.

## Project layout

| Path | Purpose |
| --- | --- |
| `onesis-linux/medicat.py` | Current Linux runner |
| `onesis-linux/export.sql` | Main ONESIS query |
| `onesis-linux/class_rules.sql` | Class-standing rules |
| `onesis-linux/student_attributes.sql` | Batched attribute lookup |
| `onesis-linux/test_medicat.py` | Local tests |
| `onesis-linux/compare_exports.py` | Export comparison utility |
| Root-level Python and SQL files | Legacy implementations and migration references |

## Publishing and data handling

Exclude virtual environments, caches, runtime output, logs, credentials, student exports, detailed comparisons and generated reports from GitHub. Review migration references and packaged archives as well as source files. Institution-specific defaults remain in the implementation and should be reviewed before public release.

This documentation update does not publish the project or certify the entire folder for public release.
