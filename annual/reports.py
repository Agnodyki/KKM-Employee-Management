from io import BytesIO
from datetime import date

from django.http import HttpResponse
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from employee.models import Employee
from salary.models import SalaryConfiguration
from .services import employee_annual_summary


def annual_grid_excel(employee, tax_year_start):
    summary = employee_annual_summary(employee, tax_year_start)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Annual Grid'
    sheet.append([f'Annual salary grid: {employee.name}'])
    sheet.append([
        f'Tax year: {summary["tax_year_start"]} to {summary["tax_year_end"]}',
    ])
    headers = [
        'Month',
        'Actual / estimate',
        *(column['label'] for column in summary['head_columns']),
        'Gross credits',
        'Deduction debits',
        'Tax deducted',
    ]
    sheet.append(headers)
    for row in summary['rows']:
        sheet.append([
            row['month'],
            row['status'],
            *row['column_values'],
            row['gross'],
            row['deductions'],
            row['tax_deducted'],
        ])
    totals = [
        'Year total',
        '',
        *[
            sum(row['column_values'][index] for row in summary['rows'])
            for index in range(len(summary['head_columns']))
        ],
        summary['projected_gross'],
        summary['projected_deductions'],
        sum(row['tax_deducted'] for row in summary['rows']),
    ]
    sheet.append(totals)
    for row in sheet.iter_rows(min_row=4, min_col=1, max_col=1):
        row[0].number_format = 'mmm yyyy'
    sheet.freeze_panes = 'C4'
    sheet.auto_filter.ref = sheet.dimensions
    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type=(
            'application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet'
        ),
    )
    response['Content-Disposition'] = (
        f'attachment; filename="annual-{employee.employee_code}-'
        f'{tax_year_start.year}-{tax_year_start.year + 1}.xlsx"'
    )
    return response


def annual_consolidated_pdf(tax_year_start):
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    institution = configuration.institution_name if configuration else 'Institution'
    rows = []
    for employee in Employee.objects.select_related('category', 'department').order_by(
        'category__label', 'department__name', 'employee_code'
    ):
        summary = employee_annual_summary(employee, tax_year_start)
        rows.append([
            employee.employee_code,
            employee.name,
            employee.category.label,
            employee.department.name,
            summary['projected_gross'],
            summary['projected_deductions'],
            summary['projected_gross'] - summary['projected_deductions'],
        ])
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=12 * mm,
        leftMargin=12 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    content = [
        Paragraph(institution, styles['Title']),
        Paragraph(
            f'{configuration.annual_report_title if configuration else "Consolidated annual salary"}: {tax_year_start:%d/%m/%Y} - '
            f'{tax_year_start.year + 1:04d}/03/31',
            styles['Heading2'],
        ),
        Spacer(1, 8),
    ]
    table_rows = [['Employee code', 'Employee', 'Group', 'Section', 'Gross', 'Deductions', 'Net']]
    table_rows.extend(rows)
    table_rows.append([
        '', 'Totals', '', '',
        sum(row[4] for row in rows),
        sum(row[5] for row in rows),
        sum(row[6] for row in rows),
    ])
    table = Table(table_rows, repeatRows=1, colWidths=[22 * mm, 36 * mm, 28 * mm, 28 * mm, 22 * mm, 24 * mm, 22 * mm])
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#176b52')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (4, 1), (-1, -1), 'RIGHT'),
        ('FONTSIZE', (0, 0), (-1, -1), 7),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    content.append(table)
    document.build(content)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="annual-consolidated-{tax_year_start.year}-'
        f'{tax_year_start.year + 1}.pdf"'
    )
    return response


def sample_annual_consolidated_pdf():
    """Return a printable sample consolidated annual salary statement."""
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    institution = configuration.institution_name if configuration else 'Institution'
    title = configuration.annual_report_title if configuration else 'Consolidated annual salary'
    tax_year_start = date(2026, 4, 1)
    rows = [
        ['SAMPLE-001', 'Sample Employee', 'Teaching', 'Sample Department', 1094400, 132000, 962400],
        ['SAMPLE-002', 'Sample Employee Two', 'Non-teaching', 'Sample Department', 846000, 96000, 750000],
    ]
    buffer = BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=12 * mm, leftMargin=12 * mm, topMargin=14 * mm, bottomMargin=14 * mm)
    styles = getSampleStyleSheet()
    content = [
        Paragraph(institution, styles['Title']),
        Paragraph(f'{title}: {tax_year_start:%d/%m/%Y} - 31/03/{tax_year_start.year + 1}', styles['Heading2']),
        Spacer(1, 8),
    ]
    table_rows = [['Employee code', 'Employee', 'Group', 'Section', 'Gross', 'Deductions', 'Net']]
    table_rows.extend(rows)
    table_rows.append(['', 'Totals', '', '', sum(row[4] for row in rows), sum(row[5] for row in rows), sum(row[6] for row in rows)])
    table = Table(table_rows, repeatRows=1, colWidths=[22 * mm, 36 * mm, 28 * mm, 28 * mm, 22 * mm, 24 * mm, 22 * mm])
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#176b52')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (4, 1), (-1, -1), 'RIGHT'),
        ('FONTSIZE', (0, 0), (-1, -1), 7),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    content.append(table)
    document.build(content)
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename="sample-consolidated-annual-salary.pdf"'
    return response
