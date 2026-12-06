from datetime import date

from django.core.exceptions import ValidationError
from django.utils import timezone

from salary.models import SalaryLine, SalaryMonth


def tax_year_end(tax_year_start):
    if (tax_year_start.month, tax_year_start.day) != (4, 1):
        raise ValidationError('Tax year must start on 1 April.')
    return date(tax_year_start.year + 1, 3, 31)


def _month_starts(start, end):
    rows = []
    current_year, current_month = start.year, start.month
    while (current_year, current_month) <= (end.year, end.month):
        rows.append(date(current_year, current_month, 1))
        current_month += 1
        if current_month == 13:
            current_year += 1
            current_month = 1
    return rows


def _locked_month_data(employee, salary_month):
    if salary_month is None:
        return {}
    lines = SalaryLine.objects.filter(
        employee=employee,
        salary_month=salary_month,
    ).order_by('side', 'head_order', 'head_name')
    data = {}
    for line in lines:
        tax_status = (
            'Taxable' if line.taxable is True
            else 'Exempt' if line.taxable is False
            else 'Not classified'
        )
        key = (line.side, line.head_name, tax_status)
        data[key] = data.get(key, 0) + line.amount
    return data


def employee_annual_summary(employee, tax_year_start, today=None):
    end = tax_year_end(tax_year_start)
    today = today or timezone.localdate()
    months = _month_starts(tax_year_start, end)
    locked_months = {
        row.month: row
        for row in SalaryMonth.objects.filter(
            month__range=(tax_year_start, end),
            status=SalaryMonth.Status.LOCKED,
        ).order_by('month')
    }
    latest_locked_start = max(locked_months, default=None)
    latest_data = (
        _locked_month_data(employee, locked_months[latest_locked_start])
        if latest_locked_start
        else {}
    )
    running_year = tax_year_start <= today <= end
    columns = set()
    rows = []
    for month in months:
        salary_month = locked_months.get(month)
        if salary_month is not None:
            values = _locked_month_data(employee, salary_month)
            status = 'Actual'
            estimated = False
        elif (
            running_year
            and latest_locked_start is not None
            and month > latest_locked_start
        ):
            values = latest_data.copy()
            status = 'Estimate'
            estimated = True
        else:
            values = {}
            status = 'No locked salary'
            estimated = False
        columns.update(values)
        rows.append({
            'month': month,
            'status': status,
            'estimated': estimated,
            'values': values,
            'gross': sum(
                amount for (side, _head, _taxable), amount in values.items()
                if side == SalaryLine.Side.CREDIT
            ),
            'deductions': sum(
                amount for (side, _head, _taxable), amount in values.items()
                if side == SalaryLine.Side.DEBIT
            ),
            'tax_deducted': sum(
                amount
                for (side, head_name, _taxable), amount in values.items()
                if side == SalaryLine.Side.DEBIT
                and head_name.casefold() in {
                    'income tax tds',
                    'income tax',
                    'tax deducted at source',
                }
            ),
        })

    side_order = {
        SalaryLine.Side.CREDIT: 0,
        SalaryLine.Side.DEBIT: 1,
        SalaryLine.Side.EMPLOYER: 2,
    }
    ordered_columns = sorted(
        columns,
        key=lambda item: (side_order.get(item[0], 9), item[1], item[2]),
    )
    head_columns = [
        {
            'key': key,
            'label': (
                f'{dict(SalaryLine.Side.choices).get(key[0], key[0])}: '
                f'{key[1]} ({key[2]})'
            ),
        }
        for key in ordered_columns
    ]
    for row in rows:
        row['column_values'] = [
            row['values'].get(column['key'], 0)
            for column in head_columns
        ]
    actual_tax_deducted = sum(
        row['tax_deducted']
        for row in rows
        if row['status'] == 'Actual'
    )
    return {
        'employee': employee,
        'tax_year_start': tax_year_start,
        'tax_year_end': end,
        'rows': rows,
        'head_columns': head_columns,
        'latest_locked_month': latest_locked_start,
        'running_year': running_year,
        'actual_tax_deducted': actual_tax_deducted,
        'projected_gross': sum(row['gross'] for row in rows),
        'projected_deductions': sum(row['deductions'] for row in rows),
        'locked_month_count': len(locked_months),
    }
