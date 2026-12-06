from io import BytesIO

from django.http import HttpResponse
from openpyxl import Workbook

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
