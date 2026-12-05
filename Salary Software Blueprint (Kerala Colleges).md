# Salary Software Blueprint: Kerala Kalamandalam, Teachers and Ministerial Staff

Prepared 4 December 2026 as a hand-over document for the developer (to be built with Claude and kept on GitHub). Institution: Kerala Kalamandalam.

## 1. Read this first

**Language choice: use Python, not Rust.** Payroll is a rules-heavy problem, not a speed-heavy one. A college has a few hundred employees at most, so Python is more than fast enough. Python gives ready-made tools for logins, admin screens, database changes, PDF payslips and Excel export (Django, WeasyPrint or ReportLab, openpyxl). Rust would make the build slower and harder to change when Kerala issues a new Government Order. Python is also what the existing exam/marks software already uses, so the same developer, the same GitHub habits and the same SQLite backup plan carry over.

**Recommended stack**

- Python 3.12 with **Django** (built-in login, user roles, admin screens, database migrations)
- SQLite to start (single office, local network). PostgreSQL later if many officers use it at once
- WeasyPrint or ReportLab for payslip and statement PDFs; openpyxl for Excel
- Money stored as whole rupees (integer) or Decimal, never floating-point numbers
- pytest for tests; GitHub for code; nightly database backup

**The most important design rule: rates and scales are DATA, not code.** DA percentages, pay scales, allowance amounts, tax slabs and increment rules change every year or two (a 12th Kerala Pay Revision is also pending). Keep all of them in database tables with an "effective from" date and the Government Order number, so an officer can update them from a screen without touching the program. Never hard-code 60% or 57,700 inside the calculation.

**What has been checked and what has not.** Section 10 lists the facts found online (with the source order numbers) and the items that the developer or the college accountant must confirm from the original Government Orders before going live. Nothing in this document replaces the original G.O.s.

## 1A. Nothing is hard-coded: every rule is editable

An authorised officer must be able to change any rule from a screen, without a programmer. Kerala Kalamandalam has rules of its own (university-approved leave rules, for example), and Government Orders keep changing, so the program only holds the calculation engine; the rules live in tables.

Editable from the Admin screens:

- Modules on or off, and the menu order
- Salutations, designations, departments, employee categories, duty types
- Pay scales, pay matrix, DA percentages, allowances, deduction types and their rates or formulas
- Increment dates and rules, career advancement (CAS) year-counts, retirement age
- **Leave types, leave rules and which rule set applies to which category of employee** (section 8A)
- Tax slabs, rebate limits, standard deduction, cess, allowed deductions, per tax year (section 9)
- Institution details (name, address, TAN, signatory), financial year, payslip and statement layouts
- User roles and what each role may see or do

How editing must work, so that an edit never damages old records:

- Every rule row has **effective-from** (and optionally effective-to) dates and an **order reference** (G.O. number, Kalamandalam Syndicate or Executive Council decision, UGC regulation). Editing a rule adds a new dated version; the old version stays for old months
- A **change log** records who changed what, when, and why
- Rules are written as **parameters**, not program code: kind of rule (fixed amount, percentage of basic, slab, per completed year, per N days of duty), the number, the cap, and which other items it combines with
- A **test screen** lets the officer try a rule on a sample employee and see the result before activating it
- Master data can be **exported to and imported from Excel**, so the accountant can prepare a table offline and load it
- Rows already used in a locked salary month cannot be deleted, only closed with an end date

## 2. Who uses it (roles and login)

- **Admin**: creates users, switches modules on or off, edits master data (scales, DA, allowances, tax slabs)
- **Officer (accounts/office)**: creates employees, enters salary details, runs monthly salary, prints reports
- **Viewer / Auditor**: read-only reports
- **Employee (optional later)**: sees own payslip and annual tax statement only

Requirements: username and password for every user; passwords stored only as strong hashes (Django default, Argon2 preferred); lock after repeated wrong passwords; forced password change on first login; an **audit log** recording who changed what and when (salary data is sensitive and disputes happen); salary months can be **locked** after approval so old payslips cannot silently change.

## 3. Module system (switch on / off)

Each module is a separate Django app. A table called `Module` holds: name, enabled (yes/no), depends\_on, and sort order for the menu.

- When a module is OFF: its menu items disappear, its web addresses return "module disabled", and no other module may call it.
- When a module is turned OFF, existing data is **kept** (never deleted). Turning it back ON restores everything.
- Dependency check: a module cannot be switched ON unless the modules it depends on are ON, and cannot be switched OFF while an active module depends on it.
- **Core modules cannot be switched off**: Core (login, roles, audit, module switch) and Employee.

Modules:

- **core** (always on): users, roles, audit log, module switch, backup
- **employee** (always on): employee master record
- **payscale**: pay level and pay matrix master, designations, DA table, allowance master
- **salary**: monthly salary processing, payslip, pay bill
- **deductions**: PF, NPS, GPAIS, LIC, loans and other recoveries
- **increment**: next increment date, career advancement tracking
- **dutyallowance**: Principal, Controller of Examinations, Warden and other additional-duty allowances
- **annual**: fiscal-year accumulation per employee
- **incometax**: tax computation and Form 16 style statement
- **reports**: payslip PDF, pay bill, bank statement, Excel exports
- leave: leave types, balances, applications and sanction, with Kerala, UGC and Kalamandalam rule sets (section 8A). Later, optional: arrears, GPF/PF ledger, loan ledger, employee self-service

Dependencies: leave needs employee; salary needs employee + payscale (and reads approved leave when the leave module is ON); deductions, increment, dutyallowance, annual need salary; incometax needs annual; reports need salary.

## 4. Employee module (create employee)

Fields:

- Salutation: **Mr., Ms., Mrs., Dr., Prof., Smt., Sri** (a dropdown)
- Name, date of birth, sex, address, phone, email, PAN, bank name, account number, IFSC
- Employee code (unique, assigned by Kerala Kalamandalam; an optional PEN field is kept to fill in once PEN is available), date of joining, date of confirmation (end of probation), date of retirement (calculated from date of birth and the retirement-age setting)
- Category: **Teaching (UGC scale)** or **Ministerial / non-teaching (Kerala State scale)**
- Designation, pay level, present basic pay, last increment date, department
- Deduction enrolments: PF/GPF number, NPS (PRAN) number, GPAIS, LIC policy numbers, other recoveries
- Status: active, on leave without pay, retired, transferred

**Doctor rule:** if the salutation is **Dr.**, the system sets the "PhD holder" flag to yes automatically. The form never asks about PhD separately. The PhD date (date the degree was awarded or acquired while in service) is the only extra field asked, because some rules depend on it. Keep the flag as a derived value so it is always consistent with the salutation.

**Additional duty:** on the employee screen the officer can add one or more duty assignments (Principal, Controller of Examinations, Warden, Head of Department, others the admin adds), each with a from-date and to-date. See module dutyallowance.

## 5. Pay scale master (payscale module)

### 5.1 Teachers: 7th UGC pay (Academic Pay Levels)

Kerala adopted the UGC 2016 revision for college teachers (UGC Regulations 2018; Kerala order reported as G.O.(P) No.28/2019/HEDN dated 29/09/2019, to be confirmed). Pay is a **pay matrix**: a level, and within the level a numbered cell (stage). Each cell is about 3% above the previous one in that level.

Designation and entry pay (rationalised entry pay, verified from the Central Government order on UGC pay revision):

- **Assistant Professor**, Academic Level 10 (old AGP 6,000): entry 57,700
- **Assistant Professor (Senior Scale)**, Level 11 (AGP 7,000): entry 68,900
- **Assistant Professor (Selection Grade)**, Level 12 (AGP 8,000): entry 79,800
- **Associate Professor**, Level 13A (AGP 9,000): entry 1,31,400
- **Professor**, Level 14 (AGP 10,000): entry 1,44,200
- **Professor (HAG)**, Level 15: entry 1,82,200

Also create designations for **College Librarian / Assistant Librarian** (Levels 10, 11, 12 as per the UGC order) and **Director of Physical Education** (same pattern). Principal is a post held by a Professor at Level 14 or 15 with a separate allowance (see section 8).

**Important:** only the entry cells are listed above. The full matrix (every cell of every level) must be copied from the UGC / Kerala Government gazette tables into the `PayMatrix` table (columns: scale\_version, level, cell\_number, basic\_pay). Do not calculate the cells from the 3% rule in code; the official table rounds each cell and the rounded values are what counts.

### 5.2 Ministerial staff: Kerala State scales

Ministerial (non-teaching) staff in aided colleges follow the Kerala State pay revision. The current scales are from the **11th Pay Revision Commission, effective 1 July 2019** (G.O.(P) No. 27/2021/Fin dated 10/02/2021). Examples of posts: Lower Division Clerk, Upper Division Clerk, Senior Clerk / Head Clerk, Office Superintendent, Administrative Assistant, Librarian grades, Last Grade staff.

Store each as: post name, scale start, increment table (a Kerala scale is written like start - increment - ... - end, with the increment amount changing across stages), stagnation increment rules, and effective-from.

A new **12th Pay Revision Commission** has been constituted (order of 2026, chairman Dr V. P. Joy) and a revision is expected. Because of this, every pay scale row must carry `scale_version` (for example "11th PRC 2019" and later "12th PRC") and an effective date, and the system must support **pay fixation on revision** (moving an employee from the old scale to the new one on a given date). Plan this as a later feature, but design the tables for it now.

### 5.3 Dearness Allowance (DA) master

Table `DARate`: scheme (UGC revised scale / UGC sixth scale / State 11th PRC / pre-revised scales), percentage, effective-from, payable-from month, G.O. number, arrears note.

Facts found online (verify against the G.O.s before entering):

- **UGC / AICTE teaching staff on the revised scale (from 1.1.2016):** raised from 58% to **60%** by G.O.(P) No.109/2026/FIN dated 17 Oct 2026, payable with October 2026 salary
- **UGC teachers continuing in the 6th scale (from 1.1.2006):** 257% to **262%** under the same order
- **State Government employees, teachers and aided-institution staff on the 11th PRC scales:** raised from 35% to **37%** by order of 17 Oct 2026 (effective October, as reported)
- Earlier steps in the past year, for history and arrears: UGC 46% (Oct 2025), 50% (Feb 2026), 58% (March 2026, G.O.(P) No.26/2026/FIN); State 22% (Oct 2025), 25% (Feb 2026), 35% (from 1 March 2026, G.O.(P) No.27/2026/FIN)

**Which DA applies to which employee** is decided by the employee's pay scheme: a teacher on the UGC revised scale uses the UGC revised DA; a ministerial employee uses the State DA. Do not let the officer type the DA percentage on each employee; the system looks it up by scheme and salary month.

DA is calculated on **basic pay** (confirm whether any other pay element, such as personal pay, is included). Round to the nearest whole rupee (confirm the rounding rule in the G.O.).

### 5.4 Other allowances master

Table `AllowanceType`: name, calculation type (fixed amount, percentage of basic, slab by city class), rate, applicable category, effective-from, taxable yes/no. Typical heads: HRA, CCA, medical allowance, special allowance, personal pay, and the additional-duty allowances. **The rates must be filled in from the applicable Kerala G.O.s by the college accountant**; this document does not state them because they differ by scheme and place.

## 6. Salary module (credit and debit side by side)

### 6.1 Monthly salary entry

The officer picks the month and the employee list. For each employee the system fills:

**Credit side (earnings)**

- Basic pay (from the employee's level and cell)
- DA (percentage looked up from the DA master)
- HRA, CCA and other allowances (from the allowance master)
- Additional-duty allowances (from active duty assignments)
- Arrears or other one-time credits (manual entry, with a reason)
- **Gross salary = total of the credit side**

**Debit side (deductions)**

- PF / GPF or KASEPF (as applicable to the employee)
- NPS employee contribution (and employer contribution shown separately, because it is not deducted from salary but is needed for tax)
- GPAIS (Group Personal Accident Insurance Scheme)
- State Life Insurance / Family Benefit Scheme / LIC premiums
- Medisep or other health scheme premium (confirm applicability)
- Professional tax where applicable
- Loan and advance recoveries (installments tracked with balance)
- Income tax (TDS), taken from the income tax module if it is ON
- Society, union and other recoveries added by the admin as deduction types
- **Total deductions** and **Net salary = Gross minus Total deductions**

The deduction types are a master table (name, calculation type: fixed or percentage, rate or amount, per-employee enrolment, order of deduction). New deduction types can be added by the admin without programming.

### 6.2 Payslip layout

One A4 page per employee, with **Credits on the left and Debits on the right, side by side**, totals at the bottom of each side, and net salary in words and figures. Header: institution name, month, employee name with salutation, designation, pay level and cell, bank account. Also produce:

- **Pay bill / salary statement** for all employees in the month (Excel and PDF)
- **Bank transfer statement**
- **Deduction schedules** (one per deduction type, for remittance)

### 6.3 Month processing rules

- Process, review, then **lock** the month. Corrections after locking need Admin approval and are logged
- Take loss-of-pay and half-pay days from approved leave records (leave module, when ON, otherwise typed in); handle joining and retirement in a month (proportionate pay; confirm the rule: Kerala uses calendar-month days)
- Pay is computed from the pay record valid on the 1st of the month, with increments applied from their effective date

## 7. Increment module (next increment month)

When the officer enters or updates an employee's pay, the system calculates and displays the **next increment date**.

**Rules found online for teachers under the UGC 2016 revision, as adopted in Kerala:**

- There are **two increment dates in a year: 1 January and 1 July** (replacing the earlier single date of 1 July). An employee gets one annual increment, on whichever of the two dates follows completion of the required service
- Joining between 2 January and 1 July gives the first increment on 1 January of the next year; joining between 2 July and 1 January gives it on 1 July of the next year, subject to six months' qualifying service (confirm the exact wording in the Government of India / Kerala order)
- For aided college teachers in Kerala with a one-year probation, the **first increment after probation is given on the date the probation is declared complete**, whichever of 1 January or 1 July it falls near; the **next increment falls on the next 1 January or 1 July after six months' qualifying service**, and later increments follow annually (clarification circulated for Kerala aided colleges; confirm the source order)
- On promotion or stage change, the next increment date follows the rules for the new level (see career advancement below)
- Advance increments for M.Phil / PhD have existed under UGC rules. A **Kerala Finance Department order in November 2025 directed recovery** of some M.Phil / PhD advance increments granted since 2016, and teacher associations have objected. Because of this, build advance increments as a **switchable rule with an effective date**, defaulting to OFF until the college accountant confirms the current position

**Ministerial staff (State scales):** the increment date rule must be taken from the Kerala Service Rules and the 11th PRC order (for example a fixed annual date versus the anniversary of joining). **This was not confirmed online**, so implement it as a configurable setting per scheme and fill it in after checking the G.O.

**Career Advancement Scheme (CAS) tracker (teachers):** stage-to-stage promotion under UGC Regulations 2018 moves a teacher from Level 10 to 11 to 12 to 13A to 14. Store each teacher's date of entry into the current level and show the **earliest eligibility date** (the required years of service depend on M.Phil / PhD qualification and on the stage, so keep the year counts in a configurable table taken from the UGC regulations). The software only **flags eligibility**; the promotion itself is entered by the officer after the university or college screening committee decides.

**Pseudo-code**

- Input: date of joining, probation completion date, last increment date, scheme, advance increments
- Output: next increment date, and the new basic pay (next cell in the same level)
- Show a warning when an increment is due in the current salary month; apply it automatically on locking if the officer confirms

## 8. Additional-duty allowance module

Some teachers get an extra allowance for additional duties such as **Principal, Controller of Examinations, Warden**, and possibly Vice Principal, Head of Department, NSS / NCC officer, Bursar and others.

- Master table `DutyType`: name, allowance (fixed amount or percentage), effective-from, taxable yes/no
- Table `DutyAssignment`: employee, duty type, from-date, to-date (open-ended allowed), order reference
- Salary processing adds the allowance for each month where the duty is active, and prorates for part months
- The amounts must be filled in by the accountant from the applicable orders; this document does not state them

## 8A. Leave module (Kerala rules, UGC rules and Kalamandalam special rules)

The leave module records leave, keeps each person's balances, and tells the salary and increment modules what the leave does to pay and service. It follows three layers of rules, all stored as editable data (section 1A):

1. **Kerala Service Rules, Part I (KSR)** and Kerala Government orders: used for ministerial and other non-teaching staff, and for teachers where the Government order applies to them
2. **UGC regulations** (Regulations 2018 and the UGC leave rules for teachers): used for teachers on the UGC scale
3. **Kerala Kalamandalam special rules** approved by the university: these sit on top. Where a Kalamandalam rule exists for a leave type, it **overrides** the layer below; otherwise the category's normal rule applies

Each employee category (Teaching or Ministerial) is linked to a default rule set in the admin screen, and an individual employee can be given a different one if needed (for example a Kalamandalam-specific category). The order of priority itself is a setting.

### Leave types and what was found online

All values below must be checked against the original KSR, UGC regulations and Kalamandalam orders before entry. They are listed as examples of how the rules are shaped.

| Leave type | Kerala Service Rules (reported) | UGC rules for teachers (reported) |
| --- | --- | --- |
| Casual leave | 20 days a year for non-vacation staff; 15 days for teaching staff of educational institutions | Treated as duty; number of days per UGC regulation or university statute (confirm) |
| Earned leave | 1 day for each 11 days of duty (non-vacation staff); at most 300 days accumulated; at most 180 days at a time | Earned by duty; earned leave plus commuted leave together at most 240 days at a time |
| Half pay leave | 20 days for each completed year of service | Earned for each completed year of service (days to confirm) |
| Commuted leave | On medical certificate, half pay leave debited at twice the days | Up to half the half pay leave due; twice the days debited; at most 240 days in the whole service |
| Leave not due | Debited against half pay leave earned later | At the Vice-Chancellor's discretion, debited against later half pay leave |
| Extraordinary leave / leave without allowance | No pay; effect on increment and service depends on the type | No pay; not earned by duty |
| Maternity leave | 180 days on full pay | 180 days on full pay, twice in the whole career |
| Paternity leave | 10 days for each of two children (some sources say 15; confirm) | As per Central Government rules (confirm) |
| Special casual leave / duty leave | Special casual leave for listed purposes such as national championships | Duty leave for conferences, UGC meetings and similar; may be combined with earned, half pay or extraordinary leave or casual leave |
| Study leave, sabbatical, child care | Study leave up to 12 months at a time and 24 months in service (reported) | Study leave, sabbatical leave and child care leave under the UGC regulations |
| Kalamandalam special leave | Defined by the university (for example for performances, tours, festivals; to be supplied) | Same |

### What a leave type record holds (all editable)

- Code, name, rule set (Kerala, UGC, Kalamandalam), applicable categories and sex (for maternity and paternity)
- Unit: whole days or half days; whether holidays in between count
- **Credit rule**: fixed number per calendar year or financial year, per completed year of service, per N days of duty, or none; credit dates (for example 1 January and 1 July)
- **Limits**: maximum balance, maximum at a time, maximum in the whole service, whether the balance lapses at year end or carries forward
- **Pay effect**: full pay, half pay, no pay, or a formula (for example half pay plus full DA)
- **Service effect**: whether the leave counts as qualifying service for increment, for career advancement and for probation. If it does not, the next increment date moves forward by the number of days
- **Debit rule**: for commuted leave and leave not due, which account is debited and at what ratio (for example twice)
- **Combination table** (LeaveCombination): which leave types may be taken together or in continuation, and which may not
- Whether a medical certificate or an order is needed, and the minimum or maximum days per application
- Whether it can be encashed on retirement or surrendered, and the limit

### Records and workflow

- **Leave ledger**: every credit and debit is a dated row (opening balance, annual credit, leave taken, commutation, lapse, correction). A balance is always the total of the ledger, so the officer can see how any figure arose
- **Leave application**: employee, leave type, from and to date, reason, attachment (for example a medical certificate), then recommended by the head of department, then sanctioned or rejected by the sanctioning authority, with an optional cancellation or curtailment. Who may recommend and sanction is a role setting
- The system **checks the rules when an application is entered**: balance available, maximum at a time, allowed combinations, overlaps with other leave, and shows a clear message if a rule would be broken (the sanctioning authority can override with a recorded reason)
- **Year-end and half-year processing**: credit leave, apply lapse and carry-forward, produce the closing balance statement
- **Retirement and leave encashment**: show earned leave at credit and the encashable amount where the rule allows

### How leave connects to other modules

- **Salary**: approved leave without pay and half pay leave are sent to the salary month so the pay is reduced or halved automatically; maternity and full-pay leave leave the pay unchanged
- **Increment and CAS**: leave that does not count as qualifying service moves the next increment date and the career-advancement eligibility date
- **Reports**: leave register, balance statement per employee, month-wise leave summary for the pay bill, and a list of employees with a leave type nearly exhausted

### To be supplied by Kerala Kalamandalam

The written special leave rules (statutes, ordinances, Syndicate or Executive Council decisions): leave type, who is eligible, days, pay effect, and whether it counts as service. Enter each as a Kalamandalam rule with its order number and date, so the program applies it without any code change.

## 9. Annual accumulation and Income Tax modules

### 9.1 Fiscal-year accumulation (annual module)

For each employee, per **fiscal year (1 April to 31 March)**, add up month by month: gross salary by head (basic, DA, HRA, other), arrears, each deduction head, and tax already deducted. Show a month-wise grid for the whole year and allow export. For the **running year**, show actuals so far plus an estimate for the remaining months (projected from the current month), which tax planning needs.

### 9.2 Income tax calculation (incometax module)

Per employee per year:

- **Taxable salary** = gross salary of the year minus allowances exempt by law, minus the standard deduction
- Add other income declared by the employee (interest, etc.) if the college wants this
- **Regime choice per employee: new or old.** The system computes both and shows the saving of each
- Old regime deductions: Section 80C (PF/GPF, LIC, others), 80CCD(1) and 80CCD(1B), 80D, housing loan interest, HRA exemption where applicable. New regime allows far fewer deductions (employer NPS contribution under 80CCD(2) is the key one)
- Rebate under section 87A, surcharge where applicable, and 4% health and education cess
- **Monthly TDS**: (estimated annual tax minus tax already deducted) divided by the remaining months, recalculated every month, feeding the debit side of the payslip
- Outputs: yearly tax statement, **Form 130 style summary (Form 16 for years up to FY 2025-26)**, and tax figures ready for filing the return. The official Form 130 (earlier Form 16) and the quarterly TDS return (Form 138, earlier 24Q) are normally generated from the tax department's utility, so this module should produce the numbers in the layout those forms need, not replace them

**Tax facts found online for FY 2026-27:**

- The slab rates were **unchanged in Budget 2026**; the new regime is the default
- New regime: standard deduction **75,000**; no tax up to a taxable income of **12 lakh** because of the section 87A rebate (maximum 60,000), so a salaried person with gross salary up to 12.75 lakh pays no tax
- Old regime: basic exemption 2.5 lakh; slabs 5% (2.5 to 5 lakh), 20% (5 to 10 lakh), 30% above 10 lakh; standard deduction 50,000
- New regime slabs (as commonly published, to be confirmed against the Finance Act): nil to 4 lakh, 5% (4 to 8), 10% (8 to 12), 15% (12 to 16), 20% (16 to 20), 25% (20 to 24), 30% above 24 lakh
- The **Income-tax Act, 2025** came into force on 1 April 2026 and uses the term "tax year"; the 1961 Act still applies to income up to 31 March 2026. Form numbers and section numbers differ, so keep section references in a configurable table

Store slabs, rebate limits, standard deduction and cess as **TaxRule rows per financial year** so next year's Budget does not need a code change.

### 9.3 Income tax statement for filing (earnings, deductions, tax)

For each employee and each tax year the software produces a printable **Income Tax Statement** (PDF and Excel) that the employee can use to file the return and that the office can use for its own TDS records. It reads the annual module's totals, so no figure is typed twice.

Contents:

1. **Header**: employee name, employee code, PAN, designation, tax year, institution name and TAN, regime chosen
2. **Month-wise earnings**: for each month April to March, basic pay, DA, HRA and other allowances, additional-duty allowances, arrears, gross; with annual totals
3. **Salary income**: gross salary, allowances exempt by law, standard deduction, income chargeable under the head Salary, and other income declared by the employee
4. **Deductions**: the monthly deductions totalled for the year, head by head (PF/GPF, NPS employee contribution, GPAIS, LIC and insurance, loan repayments, others), then the deductions allowed for tax in the chosen regime, using the employee's declaration (Form 124, earlier Form 12BB)
5. **Tax computation**: taxable income, tax by slab, rebate, surcharge if any, 4% cess, total tax. **Both regimes are shown side by side** with the difference, so the employee can see which is better
6. **Tax deducted**: month-wise TDS, total deducted, balance payable or refund due
7. **Summary box** in the layout of the tax department's salary certificate, so figures can be copied into the return

**Current rules, and how the software keeps up.** The program cannot assume the tax law stays the same: slabs, rebate, standard deduction, allowed deductions and form names are stored in the TaxRule tables per tax year (section 1A). Every statement prints "rules as on \<date>, source \<order or Finance Act>". Because the software runs on a local network, it will not fetch the law by itself; instead the Admin screen shows each year's rule set, its **verified-on date** and a reminder to review it every April after the Budget and whenever the tax department issues a change.

**What was found online about the current rules (as of 5 December 2026):**

- The **Income-tax Act, 2025** applies from 1 April 2026. Income is reported by **tax year** (the 12 months from 1 April), not previous year and assessment year
- **Form 130 replaces Form 16** as the employer's salary TDS certificate for Tax Year 2026-27. The first Form 130 is due by 15 June 2027. For FY 2025-26, employers issued Form 16 by June 2026
- **Form 124 replaces Form 12BB** (the employee's declaration of deductions, HRA and home loan interest to the employer)
- The quarterly salary TDS return is **Form 138** (earlier Form 24Q), and the employee's annual tax statement is **Form 168** (earlier Form 26AS)
- TDS on salary falls under **section 392** of the new Act
- The new regime has a standard deduction of 75,000 and no tax up to a taxable income of 12 lakh through the rebate; the slabs are as listed in section 9.2

The software prepares the figures in these layouts. The official Form 130 and the TDS return must still be generated and filed through the tax department's systems (TRACES and the e-filing utility), because only those are valid. Confirm section numbers and form numbers on the tax department's site before each year starts.

### 9.4 Tax rules import (Excel template)

Tax rules are updated by importing one Excel file per tax year. A ready-made template, **Tax\_Rules\_Template\_TY2026-27.xlsx**, is supplied with this blueprint, pre-filled with the Tax Year 2026-27 rules and instructions on its first sheet. The developer must build the import screen to read exactly this file.

**Sheets the importer reads** (names and the column headings in row 1 must match exactly; data starts in row 2):

- **Rule Set**: tax year name, start and end dates, effective-from date, Act, source, verified-on date, verified-by
- **Slabs New**: From, To, Rate (leave To empty in the last row)
- **Slabs Old**: Age group, From, To, Rate
- **Parameters**: Code, Description, Regime, Value, Unit, Status, Source (standard deduction, rebate limits, cess, employer NPS percentage)
- **Surcharge**: Regime, Income above, Surcharge rate
- **Deductions**: Code, Name, section in the earlier Act, section in the Income-tax Act 2025, allowed in old regime, allowed in new regime, Limit, Limit type
- **Forms**: Purpose, earlier name, name under the 2025 Act, applies from (for statement headings)
- **READ ME** and **Test Tax** are for people and are **not imported**

**Import screen (Admin, Tax Rules, Import):**

1. Admin chooses the .xlsx file
2. The program **validates** it: all sheets and headings present; numbers are numbers; dates are valid; rates between 0 and 100%; slabs start at 0, have no gaps or overlaps, and only the last slab has an empty To; Age group values are from the allowed list; no duplicate Code. Any error is shown with the sheet name and row number, and nothing is imported
3. A **preview** shows the new rule set beside the one currently active, with every changed value highlighted, and a sample employee's tax under both
4. If any row has Status "To verify", the screen shows a warning. A setting (default ON) **refuses activation** while any row is not "Verified", and requires Verified on and Verified by in the Rule Set sheet
5. Admin presses **Activate**. The rule set becomes a new dated version (TaxRule rows for that tax year). Months already locked keep the rules they used
6. The import is written to the **audit log** (user, time, file name, and a copy of the file is stored)
7. **Rollback**: the previous version can be re-activated with one click

The program never fetches tax rules by itself. A person prepares and verifies the file, then imports it. Every statement prints the rule set name, source and verified-on date (section 9.3).

**The same method can be used for other master data**: DA rates, pay matrix, allowances, deduction types and leave rules, each with its own template sheet and the same validate, preview, activate and rollback steps. Build the tax import first, then reuse the import engine.

## 10. What was verified and what still needs checking

**Found and cross-checked in online reports and Government documents**

- UGC DA 60% / 262% (G.O.(P) No.109/2026/FIN, 17 Oct 2026, reported by a news site; confirm on the Finance Department site or the Accountant General (Kerala) DA rates page)
- State DA 37% (reported; the Accountant General's table showed 35% from 1.3.2026 as its latest line at the time, so confirm the 37% order number)
- UGC Academic Levels and entry pays (Central Government order on UGC pay revision)
- Two increment dates, 1 January and 1 July (Central order and a Kerala aided-college clarification)
- Tax figures for FY 2026-27 (several tax sites; slabs unchanged)

**Not found or not confirmed; the accountant must confirm from the original order**

- The full pay matrix (every cell) for UGC levels and for Kerala State scales
- HRA, CCA and all additional-duty allowance rates (Principal, Controller of Examinations, Warden)
- Kerala increment date rule for ministerial staff
- Current status of M.Phil / PhD advance increments in Kerala after the November 2025 recovery order
- CAS year-counts per stage for each qualification category
- Which PF scheme applies to which employee, and the NPS or statutory pension arrangement in force for staff appointed after 2013
- Whether this college's salary is processed through the government's own payroll system (SPARK) or only through its own accounts; this changes how much of the software is needed. Also needed from Kerala Kalamandalam: the written special leave rules approved by the university, and the pay scheme each staff category follows

## 11. Database design (starting point)

Main tables: User, Role, Module, AuditLog, Employee, DutyAssignment, PayScaleVersion, PayLevel, PayMatrix, Designation, DARate, AllowanceType, EmployeeAllowance, DeductionType, EmployeeDeduction, LoanAccount, LeaveType, LeaveRule, LeaveCombination, LeaveLedger, LeaveApplication, SalaryMonth (with locked flag), SalaryLine (one row per employee per head per month), IncrementHistory, CASRecord, TaxRule, EmployeeTaxDeclaration, TaxComputation.

Principles:

- Never delete salary records; mark them cancelled
- Every master row has effective\_from and order\_reference
- Keep a copy of the rates used inside each SalaryLine so old payslips can be reproduced exactly even after masters change
- Nightly encrypted backup of the database to a second location (the Google Drive backup plan already made for the exam software can be reused)

## 12. Build order for the developer

1. Project setup, Django, GitHub repository, test framework, login and roles, module switch, audit log
2. Employee module (with the Dr. rule) and the master-data screens (pay matrix, DA, allowances, deductions)
3. Salary module: payslip with credit and debit side by side, pay bill, lock month
4. Deductions with loan tracking
5. Leave module (Kerala, UGC and Kalamandalam rule sets), then the increment module and CAS tracker
6. Additional-duty allowances
7. Annual accumulation
8. Income tax module and the filing statement (section 9.3)
9. Reports and Excel exports, backup, hardening
10. Later: pay fixation for the 12th Pay Revision, arrears, employee self-service

**Testing:** prepare 10 to 15 real or realistic sample employees (a new Assistant Professor, a Dr. with CAS promotion due, a Principal with allowance, a ministerial clerk, a retiring employee, one on leave without pay) and compare the software's payslips against the accountant's manual calculation for at least three months before going live. Every rule above should have an automatic test.

## 13. Instructions to give Claude when building

Give Claude this document, then work one module at a time. For each module ask Claude to: (a) write the models, (b) write the calculation functions with tests, (c) write the screens, (d) show a worked example with real numbers. Always keep rates in master tables, and always ask Claude to list assumptions that need the accountant's confirmation.
