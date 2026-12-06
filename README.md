# Kerala Kalamandalam Employee and Salary Management

Version: 0.1.11

Python/Django application for Kerala Kalamandalam employee and salary management.

## Setup

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp settings.env.example settings.env
# Replace DJANGO_SECRET_KEY in settings.env with a generated secret.
python manage.py migrate
python manage.py runserver
```

The development settings file is required before running Django commands. For
example, generate a replacement secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Open [http://localhost:8000](http://localhost:8000); the root URL redirects to
the Django Admin sign-in page.

## Employee module

The Employee app is managed in Django Admin. Administrators can maintain
salutations, sex, employee categories, statuses, designations, departments,
and effective-dated retirement-age rules. Set a retirement-age rule before
adding employees. The rule effective on the employee's joining date is used
to calculate the retirement date; confirm this policy with the institution.
The Dr. PhD-holder flag is derived from the salutation list code, and only the
PhD date is stored as a separate field. Employee and list changes are recorded
in the audit log; it records changed field names, not values of sensitive fields.

## Pay Scale module

The Pay Scale app is a separate switchable Django app and requires Core and
Employee to be enabled. It provides dated scale versions, levels, matrix cells,
designations, DA rates, allowance rules, and dated employee pay assignments.
Rule records are append-only in Admin; create a new effective-dated version
instead of changing old rates. DA lookup returns no percentage until a matching
scheme has an effective and payable rate on file.

The initial UGC setup contains only the six requested level-1 entry pays, each
marked **To verify**. No other matrix cells, DA percentages, or allowance rates
are preloaded. Accountants can import matrix cells from an `.xlsx` workbook
with one sheet named `Pay Matrix` and the exact columns `Level Code`, `Cell
Number`, `Basic Pay`, and `Verification Status` (`To verify` or `Verified`).
The import validates and previews rows before saving, and it will not overwrite
an existing cell. Create a new dated scale version to replace historical data.

## Salary module

The Salary app is switchable and requires Core, Employee, and Pay Scale to be
enabled. Configure the institution name and rupee-rounding rule in Salary
Configuration. Monthly processing reads the employee's pay assignment valid on
the first of the month and looks up DA from its dated master record. It skips
employees with missing or unverified pay data and lists the reason rather than
using zero. Manual credit and debit lines require a reason; loss-of-pay days
are entered per employee and prorated over the month's calendar days.
Mid-month joining/retirement and half-pay proration are not included yet; their
payroll treatment needs confirmation before go-live.

After review, lock the processed month. Corrections require an Admin-approved
reason and are recorded in the audit log. Admin exports one-page-per-employee
payslips, pay-bill PDF/Excel files, and a bank-transfer Excel statement.

## Deductions module

The Deductions app is switchable and requires Core, Employee, and Salary.
Its example deduction types are listed in Admin with no rates and are marked
**Rate to be confirmed**. Configure and confirm an effective-dated rule and
order reference before it is used. Employee deductions support date ranges,
optional approved overrides, and reference numbers. Unconfigured deductions
block that employee's salary processing with a clear message.

NPS employer contributions are stored separately from salary credits and
debits. Loan recoveries are tracked against each account balance, stop at zero,
and show a planned and recovered installment schedule in Admin. Remittance
schedules can be downloaded as PDF or Excel for each deduction type.
Slab rules require the administrator to choose their basis (basic pay, basic
plus DA, or gross credits) and enter approved amount bands; no basis or bands
are assumed by default.

## Leave module

The Leave app is switchable and depends only on Core and Employee. Its initial
rule sets and requested leave-type names are empty placeholders marked **To be
confirmed**. No leave days, credits, limits, ratios, or holiday calendar are
preloaded. Confirm each rule's effective dates, categories, and order reference
before using it. Confirmed rules are preserved as dated versions, and changes
are recorded in the audit log.

Administrators can maintain category defaults, employee-specific rule sets,
holiday dates, leave combinations, and workflow groups in Django Admin. The
leave-rule `.xlsx` import validates and previews rows before saving. Applications
are checked for configured limits, balances, combinations, and date overlaps;
sanctioning authorities must record a reason when overriding a failed check.
Ledger balances are calculated from immutable dated entries, with corrections
entered as new rows. Year-end and half-year processing can add configured
credits and lapses; duty-day credits require an explicit duty-days record.

When both Leave and Salary are enabled, sanctioned no-pay and half-pay leave
feeds the salary month's loss-of-pay and half-pay calculations. Half-pay basis
must be configured on each applicable leave rule. Leave register, employee
balance, and month-wise summary reports are available as Excel downloads.

## Increment and CAS module

The Increment app is separate and switchable. It depends on Core, Employee,
and Pay Scale; Leave is optional. It starts disabled. The two increment schemes
are listed as unconfirmed placeholders, with no dates, service periods,
probation periods, or order references filled in. Enter values only after the
college confirms the governing orders.

The app calculates a future increment date from the confirmed rule, joining
date, probation completion, any recorded increment, and (when Leave is on)
sanctioned leave marked as not counting toward qualifying service. It looks up
the next cell in the same pay level and reports clearly when that cell is
missing. The employee and pay-assignment admin screens show the date; an
increment-month calendar lists employees for a chosen month.

Salary processing warns about increments in the month. An officer must select
each increment to apply; unchecked increments are left unapplied and recorded
as warnings. A confirmed increment creates a dated pay assignment and a
history record. If a configured increment falls after the first day of a
salary month, the salary run blocks locking because mid-month pay proration is
not yet implemented.

Advance increments are disabled by default and need a dated, referenced rule.
CAS requirements are editable but not prefilled. The tracker shows earliest
eligibility and whether the date has been reached; recording a promotion
creates a new pay assignment and keeps the previous assignment and CAS record.
Increment and CAS rules can be imported from validated `.xlsx` workbooks; each
import is previewed before saving. The `Increment Rules` sheet uses these
headings: `Scheme`, `Increment Dates`, `Minimum Qualifying Service Months`,
`Probation Months`, `First Increment On Probation Completion`, `Effective From`,
`Effective To`, `Order Reference`, and `Status`. Dates use comma-separated
`MM-DD` values. The `CAS Rules` sheet uses `From Level`, `To Level`,
`Qualification Category`, `Minimum Service Years`, `Effective From`,
`Effective To`, `Order Reference`, and `Status`; select the applicable pay
scale version on the import form.

## Duty allowance module

The Duty Allowance app is separate and switchable. It requires Core, Employee,
and Salary to be enabled. Its initial duty types are Principal, Controller of
Examinations, Warden, Vice Principal, Head of Department, NSS Officer, NCC
Officer, and Bursar. They have no rates or tax treatment prefilled and start
marked **To be confirmed**. Add the approved calculation, amount or percentage,
effective date, order reference, and taxable status before using a duty type.
For variable fixed allowances, add basic-pay bands in the duty type's editable
slab table.

Duty assignments are managed on the employee screen and in the Duty Assignment
admin list. Current and past assignments are shown with their dates. The same
employee cannot have overlapping assignments for one duty type. During salary
processing, each active assignment creates its own credit line; partial months
are prorated by calendar days. Employees with an unconfirmed rate or a missing
matching pay slab are skipped with a clear processing issue rather than paid
zero. The taxable flag is copied onto each generated salary line. A current
duty-holder report shows the current monthly allowance using current basic pay.

Duty types can also be imported from a validated and previewed `.xlsx` workbook
with one `Duty Types` sheet and the headings `Name`, `Calculation Type`,
`Amount or Percentage`, `Taxable`, `Effective From`, `Order Reference`, and
`Active`. Calculation types are `Fixed amount`, `Percentage of basic`, or
`Slab amount by basic pay`; slab bands are entered in Admin after import.

## Annual and Income Tax modules

The Annual app is switchable and depends on Core, Employee, and Salary. It
reports employee salary lines from locked months by month and head, including
their taxable/exempt status, and exports an Excel grid. For the running tax
year, it separates locked actuals from estimates projected from the latest
locked salary month.

The Income Tax app is switchable and depends on Annual. Only Admin and Officer
accounts can view employee tax declarations, PAN, and tax statements. Import
the supplied `Tax_Rules_Template_TY2026-27.xlsx` through Income Tax Admin to
validate, preview, and activate a dated tax-rule version. The supplied rows are
not treated as verified tax advice: with the default verification setting ON,
all rule rows must be marked **Verified** and the rule set must include
**Verified on** and **Verified by** before activation. Download a blank
template from the import screen; the original workbook for each attempt is
retained with its validation outcome in the audit history.

Create one tax declaration per employee and tax year, including regime, age
group, other income, rent paid, and deduction items from the imported rules.
The statement is available as PDF and Excel, with an all-employees Excel
summary. When Income Tax is enabled, salary processing adds a monthly TDS debit
using locked-month actuals and the current estimate. It blocks that employee
with a clear issue if the declaration or a verified rule set is missing, or a
salary credit lacks a taxable/exempt classification; it does not guess a tax
amount. Locked TDS lines retain the rule-set version and calculation snapshot
used at processing time.

The tax app does not fetch tax law or embed tax rates. All rates, thresholds,
deduction limits, and cess values come from the imported rule tables and must
be verified by the responsible officer. HRA exemptions that depend on inputs
not present in the workbook must be entered as a declared amount with the
employee's rent information; the application does not invent city or formula
inputs.

## Backup, security, roles, and demo data

The SQLite database is copied with SQLite's online backup API, so a running
salary service can be backed up safely. Use `python manage.py backup_database`
in development or `sudo kkm-salary backup` on the installed package. Admins can
also make a copy from **Core → Audit log → Create database backup**. Installed
systems run a daily systemd timer; the default keeps the newest 30 copies.
Restore with `sudo kkm-salary restore_database /path/to/backup.sqlite3` and
type `RESTORE` when asked. Restore always makes a safety copy of the current
database first.

Backups go to `./backups` in development and
`/var/lib/kkm-salary/backups` in the installed package. Set
`KKM_BACKUP_DIR`, `KKM_BACKUP_SECONDARY_DIR`, and
`KKM_BACKUP_RETENTION_COUNT` in `settings.env` to choose another folder, an
optional mounted second location, and how many copies to keep. Make sure a
second drive is mounted and writable by the `kkm-salary` service account.

Copy [settings.env.example](./settings.env.example) to `settings.env` for local
development and replace its example key with a generated secret. The installed
package creates `/etc/kkm-salary/settings.env` with a random key. The secret
key, allowed hosts, and debug setting are read only from this file; debug is
off unless the file explicitly enables it. New accounts must change their
password at first sign-in. Passwords must be at least 12 characters; five
wrong attempts lock an account for 15 minutes. Sessions expire after 30 minutes
of inactivity. Admins can review and unlock accounts in **Core → Account
profiles**.

Run `python manage.py configure_roles` once in a development database. The
installed package sets up the default **Admin**, **Officer**, **Viewer**, and
**Employee** groups after database migrations. Admin has full system access;
Officer can enter employee and payroll data; Viewer can see only non-personal
rule masters, not employee, salary, bank, or tax records. The Employee group is
reserved and has no access until employee self-service is implemented. The
read-only audit screen is available to Admins and can be filtered by user,
date, and module.

`python manage.py seed_demo` creates twelve invented employees and rules whose
names and references begin with **DEMO**. It refuses to run if any employee is
not marked DEMO and does not run during package installation. Use a disposable
development database only; the seed command does not change module switches.
The tests process three DEMO salary months and compare payroll, loan, leave,
and synthetic annual-tax values with handwritten calculations. Test tax rules
are invented fixtures, not real rates.

For deployment, run `sudo kkm-salary check --deploy` after setting the real
host names. A clean HTTPS deployment also needs a trusted TLS reverse proxy and
`DJANGO_HTTPS_ENABLED=True` in `settings.env`; do not enable that flag before
HTTPS is working. The packaged service otherwise uses HTTP and should be
limited to a trusted local network and firewall.
