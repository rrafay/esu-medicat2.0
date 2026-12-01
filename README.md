# Medicat: direct ONESIS export on Linux

This standalone replacement reads ONESIS Oracle tables using plain SELECT queries,
formats the Medicat file in Python, and optionally uploads it by SFTP and emails
the outcome. It does not call MFRAME, application views, stored procedures,
SQL*Plus, WinSCP, or Ellucian Integration Designer. The old job remains separate.

**Status: implementation ready for export-only testing, not yet verified against
your live ONESIS database.** Local tests use synthetic data and mocked connections.
The base-table rules below still need comparison against a trusted export before
switching production delivery. No upload, email or server installation was performed.

## Install on the Linux server

Copy this entire folder to `/home/amudassar/Documents/Projects/medicat/onesis-linux`.
Keep the three SQL files beside medicat.py. Then:

```bash
cd /home/amudassar/Documents/Projects/medicat/onesis-linux
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m unittest -v test_medicat.py
export ONESIS_USER='ELLUCIAN_RMUDASSAR'
export MEDICAT_ROOT="$HOME/Documents/Projects/medicat/onesis-output"
python medicat.py --check-db
python medicat.py --export-only
```

Each database command prompts for the password without displaying it. Do not put
passwords into source code. Interactive commands must run directly in the terminal,
not through a here-document. The defaults are host `bandb-prod.ec.passhe.edu`, port
`8000`, SID `PROD`; override with ONESIS_HOST, ONESIS_PORT, ONESIS_SID if needed.
No tnsnames.ora or Oracle Client installation is required for this Thin-mode runner.
The server must have network access and your account needs SELECT on the tables.

Use Python 3.9 or newer on Linux. Dependencies are pinned in requirements.txt;
their Python support can be checked at
[python-oracledb](https://pypi.org/project/oracledb/4.0.2/) and
[Paramiko](https://pypi.org/project/paramiko/5.1.0/).

## Output and delivery

- Export: `$MEDICAT_ROOT/runs/<unique-run>/ESU_MEDICAT.txt`.
- Run status and totals: the same directory's `status.json`.
- Logs: `$MEDICAT_ROOT/log/<unique-run>.log`.
- After confirmed upload: `$MEDICAT_ROOT/previous/esu_medicat_<unique-run>.txt`.
- Failed validation leaves a `.partial` file, never a publishable export.
- Failed upload retains the validated file. An attempted upload can have an
  uncertain remote outcome; inspect the remote file before retrying.

`--export-only` never uploads or emails. No mode is selected by default.
After comparing a new export with the existing job and confirming its field rules:

```bash
# Read-only SFTP login and host-key check; no upload and no database access
python medicat.py --check-sftp
# Generate, validate, upload, archive; no email
python medicat.py --upload
# Same operation, plus success/failure email
python medicat.py --upload --notify
```

SFTP uses `ftp.medicatconnect.com`, the original pinned RSA host key, and username
`1303EStroudsburgFTP` (MEDICAT_USER overrides). MEDICAT_PASSWORD is prompted when
needed. The remote filename is `esu_medicat.txt`, in the account's default directory.
Upload overwrites that filename as the legacy job did. There is no automatic retry.

Email defaults to the existing SMTP relay `tigger.admin.esu.edu:25`, from
`bigiron@esu.edu`, to `dailyjobs@esu.edu`. Override MEDICAT_SMTP_HOST,
MEDICAT_SMTP_PORT, MEDICAT_MAIL_FROM, MEDICAT_MAIL_TO as needed. This preserves the
legacy anonymous relay setup; confirm the Linux host is authorized to use it.
Exit codes: 0 success; 1 failure; 2 successful processing but notification failed.
An exit code of 2 does not mean the upload should be repeated.

## Database dependencies

| Schema | Tables | Purpose |
|---|---|---|
| SATURN | SRBRICC | Medicat term configuration |
| SATURN | SFBETRM, STVESTS, SFRSTCR, STVRSTS | Enrollment and registration eligibility |
| SATURN | SPRIDEN, SPBPERS, SGBSTDN | Identity, demographics, effective student record |
| SATURN | SPRADDR, SPRTELE | Addresses and address-linked phones |
| GENERAL | GTVSDAX, GOREMAL | Address priority configuration and email |
| SATURN | SHRTGPA, SGRSATT, SGRCLSR, SGRCATT | Earned credits, student attributes and class rules |

SYS.DUAL supplies the database date. SQL built-ins and WITH clauses are used, but
no application views or custom database functions are called. Class standing is
calculated in Python from the listed tables. All reads share a read-only transaction
snapshot; no database records are changed. Schema-qualified names assume these
objects are base tables in your ONESIS instance; verify that during deployment.

## File specification

UTF-8 without BOM, CRLF lines, 43 pipe-separated fields, no header, one record per
student. Empty reserved fields retain their delimiters. Field positions below are
one-based; all positions not listed remain empty.

| Fields | Content |
|---|---|
| 3–7 | Student ID, last name, first name, middle initial, sex |
| 8–11 | Street, city, state, ZIP |
| 12, 14 | Home phone, second address-linked phone |
| 15 | Birth date MM/DD/YYYY |
| 16, 17 | Literal 7, 7 |
| 19 | Active UNIV email only; no other email-type fallback |
| 20, 21 | Literal 2, 0 |
| 33 | Class: FR=1, SO=2, JR=3, SR=4, GR/DR=5 |
| 34 | January 1 of admission-term year |
| 35 | Part time=2, full time=3, other=1 |
| 36 | ESU |
| 43 | Export database date MM/DD/YYYY |

Email chooses preferred UNIV first, then latest activity and surrogate ID. Missing
UNIV produces a blank field. This email type is explicitly confirmed by the user.
Validation rejects delimiter/newline contamination, selected overlength fields,
duplicate student IDs, missing core records, missing/future DOBs, masked sex `*`,
and exports where every DOB is identical. These checks do not detect every possible
masking pattern. Do not treat masked exports as production-ready.

## Rules requiring verification before production

1. Enrollment uses ESU VPDI 003320, headcount-eligible status and at least one
   included registration. The old view's additional course/catalog joins are not
   reproduced. Status lookup codes are currently matched without VPDI predicates;
   check their institutional scope in ONESIS.
2. The student record is the latest effective term at or before the export term.
   Multiple configured terms producing the same student stop the job rather than
   silently choose a term. Counts such as 5,995 are historical, not fixed targets.
3. Address priority comes from GTVSDAX ENRLADDR/STDNADDR. Current active addresses
   are ordered by start date, sequence and surrogate ID. ENRLADDR slot 1 supplies
   the mailing address. STDNADDR slots 1 and 2 supply address-linked primary phones;
   the second phone is not automatically a CELL-type phone. Confirm these choices
   and tie-breaking against the old output; the original hidden view functions
   have not been proven equivalent. Shared contact rows are joined by eligible PIDM.
4. Class standing uses earned I/T credit through the term and the latest effective
   attribute set. Shared/ESU class-rule rows are candidates. Conflicting rule IDs or
   ambiguous winning classes fail validation rather than guess an unordered result.
5. Blank class/email/phone/address totals are written to status.json. Compare both
   membership and all 43 fields, allowing for changed export dates and source data.
   Review meaningful discrepancies before enabling upload. The query still needs
   live Oracle parsing and grant checks; local tests cannot establish data parity.

## Scheduling after acceptance

Run using the venv's absolute Python path under a dedicated account. Supply
ONESIS_USER, ONESIS_PASSWORD, MEDICAT_PASSWORD and MEDICAT_ROOT via your approved
secret mechanism or an owner-readable service environment file (mode 600).
Without credentials an unattended job fails rather than waits for input. File
creation uses private permissions and a Linux lock prevents overlapping runs using
the same output root. Set `--min-records N` to an agreed operational lower bound;
default is 1. Retention is manual: the program does not delete old student exports.
Do not schedule this job alongside the old production uploader during cutover.
