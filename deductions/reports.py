from io import BytesIO
from xml.sax.saxutils import escape

from django.core.exceptions import ValidationError
from django.http import HttpResponse
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from salary.models import SalaryConfiguration, SalaryLine, SalaryMonth


def _schedule_data(salary_month, deduction_type):
    if salary_month.status == SalaryMonth.Status.DRAFT:
        raise ValidationError(
            'Process the salary month before creating deduction schedules.'
        )
    if salary_month.processing_issues:
        raise ValidationError(
            'Resolve all salary processing issues before creating final schedules.'
        )
    if not salary_month.processed_employee_ids:
        return []

    lines = SalaryLine.objects.filter(
        salary_month=salary_month,
        side=SalaryLine.Side.DEBIT,
        employee_id__in=salary_month.processed_employee_ids,
    ).select_related('employee').order_by('employee__employee_code', 'head_order')
    return [
        {
            'employee_code': line.employee.employee_code,
            'employee_name': line.employee.name,
            'amount': line.amount,
        }
        for line in lines
        if line.calculation_snapshot.get('deduction_type_code') == deduction_type.code
    ]


def _institution_name():
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    if configuration is None:
        raise ValidationError('Configure the institution name before printing reports.')
    return configuration.institution_name


def _response(content, content_type, filename):
    response = HttpResponse(content, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def deduction_schedule_excel(salary_month, deduction_type):
    rows = _schedule_data(salary_month, deduction_type)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Deduction Schedule'
    sheet.append([_institution_name()])
    sheet.append([
        f'{deduction_type.name} remittance - {salary_month.month:%B %Y}',
    ])
    sheet.append(['Employee Code', 'Employee Name', 'Amount'])
    for row in rows:
        sheet.append([
            row['employee_code'],
            row['employee_name'],
            row['amount'],
        ])
    sheet.append(['', 'Total', sum(row['amount'] for row in rows)])
    output = BytesIO()
    workbook.save(output)
    return _response(
        output.getvalue(),
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        (
            f'deduction-{deduction_type.code}-'
            f'{salary_month.month:%Y-%m}.xlsx'
        ),
    )


def deduction_schedule_pdf(salary_month, deduction_type):
    rows = _schedule_data(salary_month, deduction_type)
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    styles = getSampleStyleSheet()
    content = [
        Paragraph(escape(_institution_name()), styles['Title']),
        Paragraph(
            (
                f'{escape(deduction_type.name)} remittance schedule - '
                f'{salary_month.month:%B %Y}'
            ),
            styles['Heading2'],
        ),
        Spacer(1, 8),
    ]
    table_rows = [['Employee Code', 'Employee Name', 'Amount']]
    table_rows.extend([
        [
            Paragraph(escape(row['employee_code']), styles['Normal']),
            Paragraph(escape(row['employee_name']), styles['Normal']),
            f'{row["amount"]:,}',
        ]
        for row in rows
    ])
    table_rows.append([
        '',
        'Total',
        f'{sum(row["amount"] for row in rows):,}',
    ])
    table = Table(
        table_rows,
        colWidths=(42 * mm, 98 * mm, 34 * mm),
        repeatRows=1,
        hAlign='LEFT',
    )
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 0.25, colors.grey),
        ('ALIGN', (2, 1), (-1, -1), 'RIGHT'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ]))
    content.append(table)
    document.build(content)
    return _response(
        buffer.getvalue(),
        'application/pdf',
        (
            f'deduction-{deduction_type.code}-'
            f'{salary_month.month:%Y-%m}.pdf'
        ),
    )
