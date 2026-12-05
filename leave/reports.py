from calendar import monthrange
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .models import LeaveApplication, LeaveLedger, LeaveType
from .services import count_leave_days, get_leave_balance, resolve_leave_type


CONTENT_TYPE = (
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
)


def _response(workbook, filename):
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type=CONTENT_TYPE)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def _format_sheet(sheet):
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column in sheet.columns:
        width = min(
            max(max(len(str(cell.value or '')) for cell in column) + 2, 12),
            48,
        )
        sheet.column_dimensions[get_column_letter(column[0].column)].width = width


def leave_register_excel(from_date=None, to_date=None):
    rows = LeaveLedger.objects.select_related(
        'employee',
        'leave_type__rule_set',
    ).order_by('employee__employee_code', 'leave_type__code', 'effective_date', 'pk')

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Leave Register'
    sheet.append((
        'Effective Date',
        'Employee Code',
        'Employee Name',
        'Leave Type',
        'Rule Set',
        'Entry Type',
        'Days',
        'Balance After Entry',
        'Reason',
    ))
    running = {}
    for row in rows:
        key = (row.employee_id, row.leave_type.code)
        running[key] = running.get(key, Decimal('0')) + row.amount
        if from_date and row.effective_date < from_date:
            continue
        if to_date and row.effective_date > to_date:
            continue
        sheet.append((
            row.effective_date,
            row.employee.employee_code,
            row.employee.name,
            row.leave_type.name,
            row.leave_type.rule_set.name,
            row.get_entry_type_display(),
            float(row.amount),
            float(running[key]),
            row.reason,
        ))
    _format_sheet(sheet)
    return _response(workbook, 'leave-register.xlsx')


def employee_leave_balance_excel(employee, as_of=None):
    as_of = as_of or timezone.localdate()
    codes = set(
        LeaveType.objects.values_list('code', flat=True)
    ) | set(
        LeaveLedger.objects.filter(employee=employee)
        .values_list('leave_type__code', flat=True)
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Leave Balance'
    sheet.append((
        'Employee Code',
        'Employee Name',
        'Leave Code',
        'Leave Type',
        'Rule Set',
        'Balance As Of',
        'Balance (Days)',
        'Rule Status',
    ))
    for code in sorted(codes):
        balance = get_leave_balance(employee, code, as_of)
        try:
            rule = resolve_leave_type(employee, code, as_of)
        except ValidationError:
            name = code
            rule_set = ''
            status = 'To be confirmed / unavailable'
        else:
            name = rule.name
            rule_set = rule.rule_set.name
            status = rule.get_status_display()
        sheet.append((
            employee.employee_code,
            employee.name,
            code,
            name,
            rule_set,
            as_of,
            float(balance),
            status,
        ))
    _format_sheet(sheet)
    return _response(workbook, f'leave-balance-{employee.employee_code}.xlsx')


def month_wise_leave_summary_excel(from_date, to_date):
    if to_date < from_date:
        raise ValidationError('End date cannot be before start date.')
    applications = LeaveApplication.objects.filter(
        status=LeaveApplication.Status.SANCTIONED,
        from_date__lte=to_date,
    ).filter(
        Q(approved_to_date__isnull=True, to_date__gte=from_date)
        | Q(approved_to_date__gte=from_date),
    ).select_related('employee', 'leave_type').order_by(
        'from_date',
        'employee__employee_code',
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Monthly Leave Summary'
    sheet.append((
        'Month',
        'Employee Code',
        'Employee Name',
        'Leave Type',
        'Pay Effect',
        'Days',
    ))
    for application in applications:
        snapshot = application.rule_snapshot
        leave_end = application.approved_to_date or application.to_date
        cursor = date(from_date.year, from_date.month, 1)
        final_month = date(to_date.year, to_date.month, 1)
        while cursor <= final_month:
            month_end = date(
                cursor.year,
                cursor.month,
                monthrange(cursor.year, cursor.month)[1],
            )
            start = max(application.from_date, cursor, from_date)
            end = min(leave_end, month_end, to_date)
            if end >= start:
                days = count_leave_days(
                    start,
                    end,
                    snapshot.get('holidays_between_count'),
                    holiday_dates=snapshot.get('excluded_holiday_dates'),
                )
                if days:
                    sheet.append((
                        cursor,
                        application.employee.employee_code,
                        application.employee.name,
                        application.leave_type.name,
                        snapshot.get('pay_effect', ''),
                        float(days),
                    ))
            cursor = (
                date(cursor.year + 1, 1, 1)
                if cursor.month == 12
                else date(cursor.year, cursor.month + 1, 1)
            )
    _format_sheet(sheet)
    return _response(workbook, 'leave-month-summary.xlsx')
