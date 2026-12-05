# KKM Employee and Salary Management

Version: 0.1.2

Python/Django application for Kerala Kalamandalam employee and salary management.

## Setup

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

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
