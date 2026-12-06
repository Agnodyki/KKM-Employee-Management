from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from employee.models import Employee
from salary.models import SalaryConfiguration

from .models import TaxRegime
from .services import active_rule_set_for_tax_year, tax_year_report


EXCEL_CONTENT_TYPE = (
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
)


def _institution_name():
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    return configuration.institution_name if configuration else 'Not configured'


def _money(value):
    if value is None:
        return ''
    return float(Decimal(value))


def _tax_statement_workbook(report):
    employee = report['employee']
    year = report['tax_year']
    rule_set = report['rule_set']
    summary = report['annual_summary']
    computations = report['computation']
    declaration = report['declaration']
    workbook = Workbook()
    cover = workbook.active
    cover.title = 'Statement'
    cover.append(['Income Tax Statement'])
    cover.append(['Employee', employee.name])
    cover.append(['Employee code', employee.employee_code])
    cover.append(['PAN', employee.pan])
    cover.append(['Designation', employee.designation.name])
    cover.append(['Tax year', year.name])
    cover.append(['Institution', _institution_name()])
    cover.append(['TAN', report['institution_tan'] or 'Not configured'])
    cover.append(['Chosen regime', declaration.get_chosen_regime_display()])
    cover.append(['Tax rule set', f'{rule_set.name} v{rule_set.version}'])
    cover.append(['Rule source', rule_set.source])
    cover.append([
        'Verified on',
        rule_set.verified_on.isoformat() if rule_set.verified_on else '',
    ])
    cover.append([])
    cover.append(['Tax calculation', 'New regime', 'Old regime'])
    labels = (
        ('gross_salary', 'Gross salary'),
        ('exempt_allowances', 'Exempt allowances'),
        ('standard_deduction', 'Standard deduction'),
        ('salary_income', 'Salary income'),
        ('other_income', 'Other income'),
        ('deductions_allowed', 'Deductions allowed'),
        ('taxable_income', 'Taxable income'),
        ('tax_before_rebate', 'Tax by slab'),
        ('rebate', 'Rebate'),
        ('marginal_relief', 'Rebate marginal relief'),
        ('surcharge', 'Surcharge'),
        ('surcharge_marginal_relief', 'Surcharge marginal relief'),
        ('cess', 'Cess'),
        ('total_tax', 'Total tax'),
    )
    for key, label in labels:
        cover.append([
            label,
            _money(computations[TaxRegime.NEW][key]),
            _money(computations[TaxRegime.OLD][key]),
        ])
    cover.append(['Tax already deducted', _money(report['actual_tds'])])
    cover.append(['Balance payable / (refund)', _money(report['balance'])])
    cover.append([
        'Tax saved under new regime',
        _money(computations['saving_new']),
    ])
    cover.append([
        'Tax saved under old regime',
        _money(-computations['saving_new']),
    ])
    cover.freeze_panes = 'A14'
    cover.column_dimensions['A'].width = 38
    cover.column_dimensions['B'].width = 28
    cover.column_dimensions['C'].width = 28

    earnings = workbook.create_sheet('Month-wise Earnings')
    earnings.append([
        'Month',
        'Actual / estimate',
        *(column['label'] for column in summary['head_columns']),
        'Gross credits',
        'Payroll deductions',
        'Tax deducted',
    ])
    for row in summary['rows']:
        earnings.append([
            row['month'],
            row['status'],
            *row['column_values'],
            row['gross'],
            row['deductions'],
            row['tax_deducted'],
        ])
    earnings.freeze_panes = 'C2'
    earnings.auto_filter.ref = earnings.dimensions

    deduction_sheet = workbook.create_sheet('Tax Deductions')
    deduction_sheet.append([
        'Code',
        'Deduction',
        'Declared amount',
        'New regime allowed',
        'Old regime allowed',
        'Section (earlier Act)',
        'Section (2025 Act)',
    ])
    deduction_maps = {
        regime: {
            row['code']: row
            for row in computations[regime]['applied_deductions']
        }
        for regime in (TaxRegime.NEW, TaxRegime.OLD)
    }
    for declared in declaration.declared_deductions.all():
        rule = rule_set.deductions.filter(code=declared.code).first()
        if rule is None:
            raise ValidationError(
                f'Deduction code {declared.code} is not in this rule set.'
            )
        new_row = deduction_maps[TaxRegime.NEW].get(declared.code)
        old_row = deduction_maps[TaxRegime.OLD].get(declared.code)
        deduction_sheet.append([
            declared.code,
            rule.name,
            declared.amount,
            _money(new_row['allowed_amount']) if new_row else 0,
            _money(old_row['allowed_amount']) if old_row else 0,
            rule.section_earlier_act,
            rule.section_2025_act,
        ])
    if 'SEC80CCD2' in deduction_maps[TaxRegime.NEW] or (
        'SEC80CCD2' in deduction_maps[TaxRegime.OLD]
    ):
        rule = rule_set.deductions.filter(code='SEC80CCD2').first()
        deduction_sheet.append([
            'SEC80CCD2',
            rule.name if rule else 'Employer NPS',
            '',
            _money(
                deduction_maps[TaxRegime.NEW].get(
                    'SEC80CCD2', {}
                ).get('allowed_amount')
            ),
            _money(
                deduction_maps[TaxRegime.OLD].get(
                    'SEC80CCD2', {}
                ).get('allowed_amount')
            ),
            rule.section_earlier_act if rule else '',
            rule.section_2025_act if rule else '',
        ])

    tds_sheet = workbook.create_sheet('Monthly TDS')
    tds_sheet.append(['Month', 'Actual / estimate', 'TDS'])
    for row in summary['rows']:
        tds_sheet.append([row['month'], row['status'], row['tax_deducted']])
    tds_sheet.append(['Total actually deducted', '', _money(report['actual_tds'])])
    tds_sheet.append([
        'Balance payable / (refund)',
        '',
        _money(report['balance']),
    ])
    for sheet in workbook.worksheets:
        for column in sheet.columns:
            letter = column[0].column_letter
            width = min(
                max((len(str(cell.value or '')) for cell in column), default=10) + 2,
                48,
            )
            sheet.column_dimensions[letter].width = max(width, 12)

    slab_sheet = workbook.create_sheet('Tax by Slab')
    slab_sheet.append([
        'Regime',
        'From',
        'To',
        'Rate',
        'Taxable band amount',
        'Tax for band',
    ])
    for regime in (TaxRegime.NEW, TaxRegime.OLD):
        for slab in computations[regime]['tax_by_slab']:
            slab_sheet.append([
                regime.title(),
                slab['from_amount'],
                slab['to_amount'],
                float(slab['rate']),
                _money(slab['taxable_amount']),
                _money(slab['tax']),
            ])
    slab_sheet.freeze_panes = 'A2'
    slab_sheet.auto_filter.ref = slab_sheet.dimensions
    for column in slab_sheet.columns:
        letter = column[0].column_letter
        slab_sheet.column_dimensions[letter].width = min(
            max((len(str(cell.value or '')) for cell in column), default=10) + 2,
            32,
        )
    chosen = computations[declaration.chosen_regime]
    certificate = workbook.create_sheet('Certificate Summary')
    certificate.append(['Salary TDS certificate summary'])
    certificate.append(['Employee', employee.name])
    certificate.append(['Employee code', employee.employee_code])
    certificate.append(['PAN', employee.pan])
    certificate.append(['Tax year', year.name])
    certificate.append(['Regime', declaration.get_chosen_regime_display()])
    certificate.append(['Gross salary', _money(chosen['gross_salary'])])
    certificate.append(['Salary income', _money(chosen['salary_income'])])
    certificate.append(['Taxable income', _money(chosen['taxable_income'])])
    certificate.append(['Total tax', _money(chosen['total_tax'])])
    certificate.append(['Tax deducted', _money(report['actual_tds'])])
    certificate.append(['Balance payable / (refund)', _money(report['balance'])])
    certificate.append(['Rule set', f'{rule_set.name} v{rule_set.version}'])
    certificate.append(['Rule source', rule_set.source])
    certificate.append([
        'Verified on',
        rule_set.verified_on.isoformat() if rule_set.verified_on else '',
    ])
    certificate.column_dimensions['A'].width = 38
    certificate.column_dimensions['B'].width = 48
    return workbook


def tax_statement_excel(report):
    workbook = _tax_statement_workbook(report)
    buffer = BytesIO()
    workbook.save(buffer)
    employee = report['employee']
    year = report['tax_year']
    response = HttpResponse(buffer.getvalue(), content_type=EXCEL_CONTENT_TYPE)
    response['Content-Disposition'] = (
        f'attachment; filename="tax-statement-{employee.employee_code}-'
        f'{year.start_date.year}.xlsx"'
    )
    return response


def tax_statement_pdf(report):
    employee = report['employee']
    year = report['tax_year']
    rule_set = report['rule_set']
    summary = report['annual_summary']
    computations = report['computation']
    declaration = report['declaration']
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        rightMargin=12 * mm,
        leftMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph('Income Tax Statement', styles['Title']),
        Paragraph(
            f'{escape(employee.name)} | Code: {escape(employee.employee_code)} | '
            f'PAN: {escape(employee.pan or "Not recorded")}',
            styles['Normal'],
        ),
        Paragraph(
            f'Designation: {escape(employee.designation.name)} | '
            f'Tax year: {escape(year.name)} | '
            f'Institution: {escape(_institution_name())} | '
            f'TAN: {escape(report["institution_tan"] or "Not configured")}',
            styles['Normal'],
        ),
        Paragraph(
            f'Chosen regime: {escape(declaration.get_chosen_regime_display())} | '
            f'Rule set: {escape(rule_set.name)} v{rule_set.version} | '
            f'Source: {escape(rule_set.source)} | Verified on: '
            f'{escape(rule_set.verified_on.isoformat() if rule_set.verified_on else "Not set")}',
            styles['Normal'],
        ),
        Spacer(1, 5 * mm),
    ]
    earnings_data = [['Month', 'Status', 'Salary head / taxability', 'Amount']]
    for row in summary['rows']:
        for column, amount in zip(summary['head_columns'], row['column_values']):
            if (
                amount
                and column['key'][1].casefold() not in {
                    'income tax tds',
                    'income tax',
                    'tax deducted at source',
                }
            ):
                earnings_data.append([
                    row['month'].strftime('%b %Y'),
                    row['status'],
                    column['label'],
                    amount,
                ])
        if row['tax_deducted']:
            earnings_data.append([
                row['month'].strftime('%b %Y'),
                row['status'],
                'Income Tax TDS',
                row['tax_deducted'],
            ])
    story.extend([
        Paragraph('Month-wise earnings and TDS', styles['Heading2']),
        Table(
            earnings_data,
            repeatRows=1,
            hAlign='LEFT',
            colWidths=[25 * mm, 25 * mm, 120 * mm, 28 * mm],
        ),
        Spacer(1, 4 * mm),
    ])
    tax_data = [['Tax computation', 'New regime', 'Old regime']]
    for key, label in (
        ('gross_salary', 'Gross salary'),
        ('exempt_allowances', 'Exempt allowances'),
        ('standard_deduction', 'Standard deduction'),
        ('salary_income', 'Salary income'),
        ('other_income', 'Other income'),
        ('deductions_allowed', 'Deductions allowed'),
        ('taxable_income', 'Taxable income'),
        ('tax_before_rebate', 'Tax by slab'),
        ('rebate', 'Rebate'),
        ('marginal_relief', 'Rebate marginal relief'),
        ('surcharge', 'Surcharge'),
        ('surcharge_marginal_relief', 'Surcharge marginal relief'),
        ('cess', 'Cess'),
        ('total_tax', 'Total tax'),
    ):
        tax_data.append([
            label,
            f'{computations[TaxRegime.NEW][key]:,.2f}',
            f'{computations[TaxRegime.OLD][key]:,.2f}',
        ])
    tax_data.extend([
        ['Tax already deducted', f'{report["actual_tds"]:,.2f}', ''],
        ['Balance payable / (refund)', f'{report["balance"]:,.2f}', ''],
        ['Tax saved under new regime', f'{computations["saving_new"]:,.2f}', ''],
        ['Tax saved under old regime', f'{-computations["saving_new"]:,.2f}', ''],
    ])
    tax_table = Table(tax_data, repeatRows=1, colWidths=[85 * mm, 45 * mm, 45 * mm])
    tax_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dce6f1')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('ALIGN', (1, 1), (-1, -1), 'RIGHT'),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#eef4e8')),
    ]))
    story.extend([
        Paragraph('Tax computation under both regimes', styles['Heading2']),
        tax_table,
        Spacer(1, 4 * mm),
    ])
    slab_data = [['Regime', 'From', 'To', 'Rate', 'Taxable amount', 'Tax']]
    for regime in (TaxRegime.NEW, TaxRegime.OLD):
        slab_data.extend([
            [
                regime.title(),
                f'{row["from_amount"]:,}',
                f'{row["to_amount"]:,}' if row['to_amount'] is not None else 'No upper limit',
                f'{row["rate"] * 100:g}%',
                f'{row["taxable_amount"]:,.2f}',
                f'{row["tax"]:,.2f}',
            ]
            for row in computations[regime]['tax_by_slab']
        ])
    slab_table = Table(slab_data, repeatRows=1)
    slab_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dce6f1')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('ALIGN', (1, 1), (-1, -1), 'RIGHT'),
    ]))
    story.extend([
        Paragraph('Tax by slab', styles['Heading2']),
        slab_table,
        Spacer(1, 4 * mm),
    ])
    deduction_data = [['Deduction code', 'Name', 'Declared', 'New allowed', 'Old allowed']]
    for code in sorted({
        row['code']
        for regime in (TaxRegime.NEW, TaxRegime.OLD)
        for row in computations[regime]['applied_deductions']
    }):
        rule = rule_set.deductions.filter(code=code).first()
        declared = declaration.declared_deductions.filter(code=code).first()
        new_row = next(
            (
                row for row in computations[TaxRegime.NEW]['applied_deductions']
                if row['code'] == code
            ),
            None,
        )
        old_row = next(
            (
                row for row in computations[TaxRegime.OLD]['applied_deductions']
                if row['code'] == code
            ),
            None,
        )
        deduction_data.append([
            code,
            rule.name if rule else code,
            f'{declared.amount:,.2f}' if declared else 'From payroll',
            f'{new_row["allowed_amount"]:,.2f}' if new_row else '0',
            f'{old_row["allowed_amount"]:,.2f}' if old_row else '0',
        ])
    if len(deduction_data) > 1:
        table = Table(deduction_data, repeatRows=1)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dce6f1')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ]))
        story.extend([
            Paragraph('Deductions head by head', styles['Heading2']),
            table,
        ])
    chosen = computations[declaration.chosen_regime]
    certificate_data = [
        ['Salary TDS certificate summary', 'Amount'],
        ['Employee', employee.name],
        ['Employee code', employee.employee_code],
        ['PAN', employee.pan or 'Not recorded'],
        ['Tax year', year.name],
        ['Regime', declaration.get_chosen_regime_display()],
        ['Gross salary', f'{chosen["gross_salary"]:,.2f}'],
        ['Salary income', f'{chosen["salary_income"]:,.2f}'],
        ['Taxable income', f'{chosen["taxable_income"]:,.2f}'],
        ['Total tax', f'{chosen["total_tax"]:,.2f}'],
        ['Tax deducted', f'{report["actual_tds"]:,.2f}'],
        ['Balance payable / (refund)', f'{report["balance"]:,.2f}'],
    ]
    certificate_table = Table(
        certificate_data,
        colWidths=[90 * mm, 55 * mm],
    )
    certificate_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dce6f1')),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('ALIGN', (1, 1), (1, -1), 'RIGHT'),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#eef4e8')),
    ]))
    story.extend([
        Spacer(1, 4 * mm),
        Paragraph('Salary TDS certificate summary', styles['Heading2']),
        certificate_table,
    ])
    document.build(story)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="tax-statement-{employee.employee_code}-'
        f'{year.start_date.year}.pdf"'
    )
    return response


def all_employees_summary_excel(tax_year):
    rule_set = active_rule_set_for_tax_year(
        tax_year,
        min(timezone.localdate(), tax_year.end_date),
    )
    if rule_set is None:
        raise ValidationError(f'No active tax rule set exists for {tax_year.name}.')
    if not rule_set.is_verified:
        raise ValidationError(
            'The active tax rule set is not verified; no tax summary is available.'
        )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Tax Summary'
    sheet.append([f'Income Tax Summary: {tax_year.name}'])
    sheet.append([f'Rule set: {rule_set.name} v{rule_set.version}'])
    sheet.append([f'Source: {rule_set.source}'])
    sheet.append([
        'Verified on',
        rule_set.verified_on.isoformat() if rule_set.verified_on else '',
    ])
    sheet.append([])
    sheet.append([
        'Employee code',
        'Employee name',
        'PAN',
        'Regime',
        'Gross salary',
        'Taxable income (new)',
        'Tax (new)',
        'Taxable income (old)',
        'Tax (old)',
        'Tax deducted',
        'Tax saved under new regime',
        'Tax saved under old regime',
        'Balance payable / (refund)',
        'Status',
    ])
    for employee in Employee.objects.select_related(
        'designation',
    ).order_by('employee_code'):
        declaration = rule_set.tax_year.employee_declarations.filter(
            employee=employee,
        ).prefetch_related('declared_deductions').first()
        if declaration is None:
            sheet.append([
                employee.employee_code,
                employee.name,
                employee.pan,
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                'Missing tax declaration',
            ])
            continue
        try:
            report = tax_year_report(employee, tax_year, rule_set)
        except ValidationError as exc:
            sheet.append([
                employee.employee_code,
                employee.name,
                employee.pan,
                declaration.get_chosen_regime_display(),
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                '',
                '; '.join(exc.messages),
            ])
            continue
        computation = report['computation']
        sheet.append([
            employee.employee_code,
            employee.name,
            employee.pan,
            declaration.get_chosen_regime_display(),
            _money(computation['income_parts']['gross_salary']),
            _money(computation[TaxRegime.NEW]['taxable_income']),
            _money(computation[TaxRegime.NEW]['total_tax']),
            _money(computation[TaxRegime.OLD]['taxable_income']),
            _money(computation[TaxRegime.OLD]['total_tax']),
            _money(report['actual_tds']),
            _money(computation['saving_new']),
            _money(-computation['saving_new']),
            _money(report['balance']),
            'Computed',
        ])
    sheet.freeze_panes = 'A6'
    sheet.auto_filter.ref = f'A6:N{sheet.max_row}'
    for column in sheet.columns:
        letter = column[0].column_letter
        sheet.column_dimensions[letter].width = min(
            max((len(str(cell.value or '')) for cell in column), default=10) + 2,
            48,
        )
    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type=EXCEL_CONTENT_TYPE)
    response['Content-Disposition'] = (
        f'attachment; filename="all-employees-tax-summary-'
        f'{tax_year.start_date.year}.xlsx"'
    )
    return response
