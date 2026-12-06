import calendar
from datetime import date, timedelta
from decimal import Decimal
from decimal import InvalidOperation
from decimal import ROUND_HALF_EVEN
from decimal import ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import AuditLog, Module
from employee.models import Employee
from payscale.models import (
    DARate,
    EmployeePayAssignment,
    PayMatrix,
    PayScheme,
    get_da_percentage,
)

from .models import (
    SalaryConfiguration,
    SalaryEmployeeInput,
    SalaryLine,
    SalaryMonth,
    SalaryMonthApproval,
)


ROUNDING_MODES = {
    SalaryConfiguration.RoundingRule.HALF_UP: ROUND_HALF_UP,
    SalaryConfiguration.RoundingRule.HALF_EVEN: ROUND_HALF_EVEN,
}


def round_to_rupee(amount, rounding_rule):
    rounding_mode = ROUNDING_MODES.get(rounding_rule)
    if rounding_mode is None:
        raise ValidationError('The configured salary rounding rule is invalid.')
    try:
        return int(Decimal(amount).quantize(Decimal('1'), rounding=rounding_mode))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError('The amount could not be rounded to a rupee.') from exc


def calculate_da_amount(basic_pay, percentage, rounding_rule):
    if basic_pay < 0 or percentage < 0:
        raise ValidationError('Basic pay and DA percentage cannot be negative.')
    return round_to_rupee(
        Decimal(basic_pay) * Decimal(percentage) / Decimal('100'),
        rounding_rule,
    )


def calculate_loss_of_pay_amount(monthly_pay, lop_days, calendar_days, rounding_rule):
    if calendar_days < 1 or lop_days < 0 or lop_days > calendar_days:
        raise ValidationError('Loss-of-pay days must be within the calendar month.')
    if monthly_pay < 0:
        raise ValidationError('Monthly pay cannot be negative.')
    return round_to_rupee(
        Decimal(monthly_pay) * Decimal(lop_days) / Decimal(calendar_days),
        rounding_rule,
    )


def calculate_half_pay_amount(monthly_pay, leave_days, calendar_days, rounding_rule):
    if monthly_pay < 0:
        raise ValidationError('Monthly pay cannot be negative.')
    return calculate_loss_of_pay_amount(
        Decimal(monthly_pay) * Decimal('0.5'),
        leave_days,
        calendar_days,
        rounding_rule,
    )


def _issue(employee, reason):
    return {
        'employee_code': employee.employee_code,
        'employee_name': employee.name,
        'reason': reason,
    }


def _salary_month_bounds(month):
    start = month.month
    last_day = calendar.monthrange(start.year, start.month)[1]
    return start, date(start.year, start.month, last_day), last_day


def calculate_hra_amount(employee, scheme, basic_pay, salary_month):
    """Calculate Kerala HRA from the configured station class rule."""
    from payscale.models import AllowanceType

    rule = (
        AllowanceType.objects.filter(
            name__iexact='House Rent Allowance',
            applicable_category=employee.category.code,
            hra_class=employee.hra_class,
            effective_from__lte=salary_month,
        )
        .filter(Q(scheme='') | Q(scheme=scheme))
        .order_by('-effective_from', '-pk')
        .first()
    )
    if rule is None or rule.rate is None:
        return None, None
    amount = Decimal(basic_pay) * rule.rate / Decimal('100')
    if rule.minimum_amount is not None:
        amount = max(amount, rule.minimum_amount)
    if rule.maximum_amount is not None:
        amount = min(amount, rule.maximum_amount)
    return amount, rule


def _active_assignment(employee_id, month_start):
    return list(
        EmployeePayAssignment.objects.filter(
            employee_id=employee_id,
            effective_from__lte=month_start,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=month_start))
        .select_related(
            'designation',
            'pay_level__scale_version',
            'pay_matrix__level',
        )
        .order_by('-effective_from')[:2]
    )


@transaction.atomic
def process_salary_month(
    salary_month,
    actor,
    confirmed_increment_employee_ids=(),
):
    month = SalaryMonth.objects.select_for_update().get(pk=salary_month.pk)
    if month.status == SalaryMonth.Status.LOCKED:
        raise ValidationError(
            'A locked salary month cannot be processed without Admin approval.'
        )
    if month.status not in (SalaryMonth.Status.DRAFT, SalaryMonth.Status.PROCESSED):
        raise ValidationError('This salary month cannot be processed in its current state.')

    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    if configuration is None:
        raise ValidationError('Configure salary settings before processing a month.')
    rounding_rule = configuration.da_rounding_rule
    if rounding_rule not in ROUNDING_MODES:
        raise ValidationError('Configure a valid salary rounding rule.')

    deductions_enabled = Module.objects.filter(
        app_label='deductions',
        enabled=True,
    ).exists()
    leave_enabled = Module.objects.filter(
        app_label='leave',
        enabled=True,
    ).exists()
    duty_allowance_enabled = Module.objects.filter(
        app_label='dutyallowance',
        enabled=True,
    ).exists()
    incometax_enabled = Module.objects.filter(
        app_label='incometax',
        enabled=True,
    ).exists()
    if deductions_enabled:
        from deductions.services import (
            build_employee_deduction_lines,
            record_loan_recoveries,
            rollback_month_loan_recoveries,
        )

        rollback_month_loan_recoveries(month, actor)

    month_start, month_end, calendar_days = _salary_month_bounds(month)
    active_employees = list(
        Employee.objects.filter(status__kind='status', status__code='active')
        .select_related('status', 'category', 'salutation')
        .order_by('employee_code')
    )
    increment_warnings = []
    issues = []
    increment_enabled = Module.objects.filter(
        app_label='increment',
        enabled=True,
    ).exists()
    confirmed_ids = set()
    for employee_id in confirmed_increment_employee_ids:
        try:
            confirmed_ids.add(int(employee_id))
        except (TypeError, ValueError) as exc:
            raise ValidationError('Invalid employee selected for increment confirmation.') from exc
    if increment_enabled:
        from increment.services import employees_with_increment_in_month

        due_increments = employees_with_increment_in_month(month_start)
        unexpected_ids = confirmed_ids - {
            employee.pk for employee, _result in due_increments
        }
        if unexpected_ids:
            raise ValidationError(
                'An employee selected for increment confirmation is not due this month.'
            )
        from increment.services import apply_increment

        for employee, result in due_increments:
            warning = {
                'employee_code': employee.employee_code,
                'employee_name': employee.name,
                'date': result.next_increment_date.isoformat(),
                'new_basic_pay': result.new_basic_pay,
                'applied': False,
                'message': result.message,
            }
            if employee.pk in confirmed_ids:
                if result.new_basic_pay is None:
                    warning['message'] = (
                        f'Not applied: {result.message}'
                    )
                    issues.append(_issue(employee, warning['message']))
                else:
                    try:
                        apply_increment(
                            employee,
                            result.next_increment_date,
                            actor,
                            calculation_as_of=month_start - timedelta(days=1),
                        )
                    except ValidationError as exc:
                        warning['message'] = f'Not applied: {"; ".join(exc.messages)}'
                        issues.append(_issue(employee, warning['message']))
                    else:
                        warning['applied'] = True
                        warning['message'] = 'Applied after officer confirmation.'
                        if result.next_increment_date != month_start:
                            issues_note = (
                                'The increment is effective after the first day of this '
                                'month; salary processing uses the pay assignment valid '
                                'on the first and does not prorate mid-month changes.'
                            )
                            warning['message'] = issues_note
                            issues.append(_issue(employee, issues_note))
            else:
                warning['message'] = (
                    'Not applied; officer confirmation was not given.'
                )
                if result.new_basic_pay is None:
                    warning['message'] += f' {result.message}'
            increment_warnings.append(warning)
    elif confirmed_ids:
        raise ValidationError(
            'The Increment module is off; salary cannot confirm increments.'
        )
    employee_inputs = {
        item.employee_id: item.loss_of_pay_days
        for item in SalaryEmployeeInput.objects.filter(salary_month=month)
    }

    new_lines = []
    included_employee_ids = []
    loan_recovery_data = []
    for employee in active_employees:
        if employee.date_of_joining > month_end:
            issues.append(_issue(employee, 'Employee joined after this salary month.'))
            continue

        assignments = _active_assignment(employee.pk, month_start)
        if not assignments:
            issues.append(_issue(employee, 'No pay assignment covers this month.'))
            continue
        if len(assignments) > 1:
            issues.append(_issue(employee, 'More than one pay assignment covers this month.'))
            continue
        assignment = assignments[0]
        cell = assignment.pay_matrix
        if cell.basic_pay is None or cell.basic_pay <= 0:
            issues.append(_issue(employee, 'The assigned pay matrix cell has no basic pay.'))
            continue
        if cell.level_id != assignment.pay_level_id:
            issues.append(_issue(employee, 'The assigned pay cell does not match the pay level.'))
            continue
        if cell.verification_status != PayMatrix.VerificationStatus.VERIFIED:
            issues.append(_issue(employee, 'The assigned basic pay cell is marked To verify.'))
            continue

        scheme = assignment.pay_level.scale_version.scheme
        da_percentage = get_da_percentage(scheme, month_start)
        if da_percentage is None:
            scheme_name = dict(PayScheme.choices).get(scheme, scheme)
            issues.append(_issue(employee, f'No DA rate is available for {scheme_name}.'))
            continue

        hra_amount, hra_rule = calculate_hra_amount(
            employee, scheme, cell.basic_pay, month_start,
        )
        if hra_rule is None:
            issues.append(_issue(
                employee,
                'No HRA rule is available for the employee station class.',
            ))
            continue

        duty_lines = []
        if duty_allowance_enabled:
            from dutyallowance.services import build_employee_duty_allowance_lines

            duty_lines, duty_issues = build_employee_duty_allowance_lines(
                employee=employee,
                salary_month=month,
                month_start=month_start,
                month_end=month_end,
                basic_pay=cell.basic_pay,
                rounding_rule=rounding_rule,
            )
            if duty_issues:
                issues.append(_issue(employee, '; '.join(duty_issues)))
                continue

        lop_days = employee_inputs.get(employee.pk, 0)
        manual_lop_days = lop_days
        half_pay_days = Decimal('0')
        leave_adjustments = {
            'no_pay_days': Decimal('0'),
            'half_pay_days': Decimal('0'),
            'half_pay_adjustments': [],
            'application_ids': [],
            'issues': [],
        }
        manual_credit_total = 0
        if deductions_enabled or leave_enabled:
            manual_credit_total = (
                SalaryLine.objects.filter(
                    salary_month=month,
                    employee=employee,
                    side=SalaryLine.Side.CREDIT,
                    is_manual=True,
                ).aggregate(total=Sum('amount'))['total']
                or 0
            )
        other_credit_total = manual_credit_total + hra_amount + sum(
            line.amount for line in duty_lines
        )
        if leave_enabled:
            from leave.services import salary_leave_adjustments
            from leave.models import LeaveType

            leave_adjustments = salary_leave_adjustments(
                employee,
                month_start,
                month_end,
            )
            if leave_adjustments['issues']:
                issues.append(
                    _issue(employee, '; '.join(leave_adjustments['issues']))
                )
                continue
            half_pay_days = leave_adjustments['half_pay_days']
            lop_days = Decimal(manual_lop_days) + leave_adjustments['no_pay_days']
        if lop_days + half_pay_days > calendar_days:
            issues.append(_issue(
                employee,
                (
                    'Manual and approved leave days exceed the '
                    f'{calendar_days} calendar days in this month.'
                ),
            ))
            continue

        basic_pay = cell.basic_pay
        da_amount = calculate_da_amount(basic_pay, da_percentage, rounding_rule)
        snapshot = {
            'designation': assignment.designation.name,
            'scale_version': assignment.pay_level.scale_version.name,
            'scale_effective_from': (
                assignment.pay_level.scale_version.effective_from.isoformat()
            ),
            'order_reference': assignment.pay_level.scale_version.order_reference,
            'level_code': assignment.pay_level.level_code,
            'cell_number': cell.cell_number,
            'cell_verification_status': cell.verification_status,
        }
        employee_lines = [
            SalaryLine(
                employee=employee,
                salary_month=month,
                side=SalaryLine.Side.CREDIT,
                head_name='Basic Pay',
                amount=basic_pay,
                head_order=0,
                taxable=True,
                rate_or_percentage=Decimal(basic_pay),
                rate_label='Basic pay from assigned cell',
                calculation_snapshot=snapshot,
            ),
            SalaryLine(
                employee=employee,
                salary_month=month,
                side=SalaryLine.Side.CREDIT,
                head_name='DA',
                amount=da_amount,
                head_order=1,
                taxable=True,
                rate_or_percentage=da_percentage,
                rate_label='DA percentage',
                calculation_snapshot={
                    'scheme': scheme,
                    'salary_month': month_start.isoformat(),
                    'rounding_rule': rounding_rule,
                },
            ),
            SalaryLine(
                employee=employee,
                salary_month=month,
                side=SalaryLine.Side.CREDIT,
                head_name='HRA',
                amount=round_to_rupee(hra_amount, rounding_rule),
                head_order=2,
                taxable=hra_rule.taxable,
                rate_or_percentage=hra_rule.rate,
                rate_label='Kerala HRA percentage of basic pay',
                calculation_snapshot={
                    'hra_class': employee.hra_class,
                    'rate': str(hra_rule.rate),
                    'minimum_amount': str(hra_rule.minimum_amount) if hra_rule.minimum_amount is not None else None,
                    'maximum_amount': str(hra_rule.maximum_amount) if hra_rule.maximum_amount is not None else None,
                    'order_reference': hra_rule.order_reference,
                },
            ),
        ]
        employee_lines.extend(duty_lines)
        loan_recoveries = []
        if deductions_enabled:
            deduction_lines, loan_recoveries, deduction_issue = (
                build_employee_deduction_lines(
                    employee=employee,
                    salary_month=month,
                    basic_pay=basic_pay,
                    da_amount=da_amount,
                    gross_credits=basic_pay + da_amount + other_credit_total,
                    rounding_rule=rounding_rule,
                )
            )
            if deduction_issue:
                issues.append(_issue(employee, deduction_issue))
                continue
            employee_lines.extend(deduction_lines)
        if incometax_enabled:
            from incometax.services import build_monthly_tds_line

            try:
                tds_line = build_monthly_tds_line(
                    employee=employee,
                    salary_month=month,
                    rounding_rule=rounding_rule,
                )
            except ValidationError as exc:
                issues.append(_issue(employee, '; '.join(exc.messages)))
                continue
            if tds_line is not None:
                employee_lines.append(tds_line)
        if lop_days:
            lop_amount = calculate_loss_of_pay_amount(
                basic_pay + da_amount,
                lop_days,
                calendar_days,
                rounding_rule,
            )
            lop_snapshot = {
                'loss_of_pay_days': str(lop_days) if leave_enabled else lop_days,
                'calendar_days': calendar_days,
                'rounding_rule': rounding_rule,
            }
            if leave_enabled:
                lop_snapshot.update({
                    'manual_loss_of_pay_days': manual_lop_days,
                    'approved_no_pay_days': str(leave_adjustments['no_pay_days']),
                    'leave_application_ids': leave_adjustments['application_ids'],
                })
            new_lines.append(SalaryLine(
                employee=employee,
                salary_month=month,
                side=SalaryLine.Side.DEBIT,
                head_name='Loss of Pay',
                amount=lop_amount,
                head_order=0,
                rate_label='Calendar days',
                calculation_snapshot=lop_snapshot,
            ))
        half_pay_groups = {}
        for adjustment in leave_adjustments['half_pay_adjustments']:
            group = half_pay_groups.setdefault(
                adjustment['basis'],
                {
                    'days': Decimal('0'),
                    'application_ids': [],
                    'basis_name': adjustment['basis_name'],
                },
            )
            group['days'] += adjustment['days']
            group['application_ids'].append(adjustment['application_id'])
        for basis, adjustment in half_pay_groups.items():
            if basis == LeaveType.HalfPayBasis.BASIC:
                half_pay_base = basic_pay
            elif basis == LeaveType.HalfPayBasis.BASIC_PLUS_DA:
                half_pay_base = basic_pay + da_amount
            elif basis == LeaveType.HalfPayBasis.GROSS_CREDITS:
                half_pay_base = basic_pay + da_amount + other_credit_total
            else:
                raise ValidationError('Unknown half-pay salary basis.')
            half_pay_amount = calculate_half_pay_amount(
                half_pay_base,
                adjustment['days'],
                calendar_days,
                rounding_rule,
            )
            new_lines.append(SalaryLine(
                employee=employee,
                salary_month=month,
                side=SalaryLine.Side.DEBIT,
                head_name=f'Half Pay Leave - {adjustment["basis_name"]}',
                amount=half_pay_amount,
                head_order=1,
                rate_label=f'{adjustment["basis_name"]} basis',
                calculation_snapshot={
                    'half_pay_leave_days': str(adjustment['days']),
                    'calendar_days': calendar_days,
                    'pay_reduction_factor': '0.5',
                    'rounding_rule': rounding_rule,
                    'leave_application_ids': adjustment['application_ids'],
                },
            ))
        included_employee_ids.append(employee.pk)
        new_lines.extend(employee_lines)
        loan_recovery_data.extend(loan_recoveries)

    existing_calculated_lines = SalaryLine.objects.filter(
        salary_month=month,
        is_manual=False,
    )
    if deductions_enabled:
        existing_calculated_lines.delete()
    else:
        preserved_line_ids = [
            line.pk
            for line in existing_calculated_lines
            if line.side == SalaryLine.Side.EMPLOYER
            or 'deduction_type_code' in line.calculation_snapshot
            or 'loan_account_id' in line.calculation_snapshot
        ]
        existing_calculated_lines.exclude(pk__in=preserved_line_ids).delete()
    SalaryLine.objects.bulk_create(new_lines)
    if deductions_enabled:
        record_loan_recoveries(month, loan_recovery_data, actor)

    month.status = SalaryMonth.Status.PROCESSED
    month.processed_by = actor
    month.processed_at = timezone.now()
    month.processed_employee_ids = included_employee_ids
    month.processing_issues = issues
    month.increment_warnings = increment_warnings
    month.save(update_fields=(
        'status',
        'processed_by',
        'processed_at',
        'processed_employee_ids',
        'processing_issues',
        'increment_warnings',
        'updated_at',
    ))
    AuditLog.objects.create(
        actor=actor,
        action='salary.month.processed',
        app_label='salary',
        object_id=str(month.pk),
        details={
            'month': month.month.isoformat(),
            'processed_employee_count': len(included_employee_ids),
            'skipped_employee_count': len(issues),
            'processing_issues': issues,
            'increment_warnings': increment_warnings,
        },
    )
    return {
        'salary_month': month,
        'processed_employee_count': len(included_employee_ids),
        'skipped_employee_count': len(issues),
        'issues': issues,
        'increment_warnings': increment_warnings,
    }


@transaction.atomic
def lock_salary_month(salary_month, actor):
    month = SalaryMonth.objects.select_for_update().get(pk=salary_month.pk)
    if month.status != SalaryMonth.Status.PROCESSED:
        raise ValidationError('Process the salary month before locking it.')
    if month.processing_issues:
        raise ValidationError(
            'Resolve all processing issues before locking the salary month.'
        )
    month.status = SalaryMonth.Status.LOCKED
    month.locked_by = actor
    month.locked_at = timezone.now()
    month.full_clean()
    month.save(update_fields=('status', 'locked_by', 'locked_at', 'updated_at'))
    AuditLog.objects.create(
        actor=actor,
        action='salary.month.locked',
        app_label='salary',
        object_id=str(month.pk),
        details={'month': month.month.isoformat()},
    )
    return month


@transaction.atomic
def approve_locked_month_amendment(salary_month, actor, reason):
    month = SalaryMonth.objects.select_for_update().get(pk=salary_month.pk)
    if not (actor.is_superuser or actor.has_perm('salary.approve_locked_salary_month')):
        raise ValidationError('Only an Admin may approve changes to a locked month.')
    if month.status != SalaryMonth.Status.LOCKED:
        raise ValidationError('Only a locked salary month can be amended.')
    if not reason or not reason.strip():
        raise ValidationError('A reason is required to approve an amendment.')

    approval = SalaryMonthApproval.objects.create(
        salary_month=month,
        approved_by=actor,
        reason=reason.strip(),
    )
    now = timezone.now()
    SalaryMonth.objects.filter(pk=month.pk).update(
        status=SalaryMonth.Status.DRAFT,
        locked_by=None,
        locked_at=None,
        updated_at=now,
    )
    AuditLog.objects.create(
        actor=actor,
        action='salary.month.amendment_approved',
        app_label='salary',
        object_id=str(month.pk),
        details={
            'month': month.month.isoformat(),
            'approval_id': approval.pk,
            'reason': approval.reason,
        },
    )
    month.refresh_from_db()
    return approval


def get_month_totals(salary_month, employee_id):
    totals = SalaryLine.objects.filter(
        salary_month=salary_month,
        employee_id=employee_id,
        employee_id__in=salary_month.processed_employee_ids,
    ).values('side').annotate(total=Sum('amount'))
    credits = 0
    debits = 0
    for item in totals:
        if item['side'] == SalaryLine.Side.CREDIT:
            credits = item['total'] or 0
        elif item['side'] == SalaryLine.Side.DEBIT:
            debits = item['total'] or 0
    return {
        'gross': credits,
        'total_deductions': debits,
        'net': credits - debits,
    }


def get_processed_employees(salary_month):
    if not salary_month.processed_employee_ids:
        return Employee.objects.none()
    return Employee.objects.filter(
        pk__in=salary_month.processed_employee_ids,
    ).select_related(
        'salutation',
        'designation',
        'category',
        'department',
    ).order_by('employee_code')


def get_employee_pay_assignment(employee, salary_month):
    month_start, _month_end, _days = _salary_month_bounds(salary_month)
    assignments = _active_assignment(employee.pk, month_start)
    return assignments[0] if len(assignments) == 1 else None


def amount_in_words(amount):
    ones = (
        'zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight',
        'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen',
        'sixteen', 'seventeen', 'eighteen', 'nineteen',
    )
    tens = (
        '', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy',
        'eighty', 'ninety',
    )

    def under_thousand(number):
        parts = []
        hundreds, remainder = divmod(number, 100)
        if hundreds:
            parts.extend((ones[hundreds], 'hundred'))
        if remainder >= 20:
            parts.append(tens[remainder // 10])
            if remainder % 10:
                parts.append(ones[remainder % 10])
        elif remainder:
            parts.append(ones[remainder])
        return ' '.join(parts)

    if amount < 0:
        return f'Minus {amount_in_words(-amount)}'
    if amount == 0:
        return 'Zero rupees only'
    if amount >= 1_000_000_000:
        raise ValidationError('Net salary is too large to write in words.')

    chunks = []
    for divisor, label in (
        (10_000_000, 'crore'),
        (100_000, 'lakh'),
        (1_000, 'thousand'),
        (1, ''),
    ):
        group, amount = divmod(amount, divisor)
        if group:
            words = under_thousand(group)
            chunks.append(f'{words} {label}'.strip())
    return f'Rupees {" ".join(chunks)} only'


def authorize_salary_admin(request, obj=None):
    return request.user.is_superuser or request.user.has_perm(
        'salary.approve_locked_salary_month'
    )
