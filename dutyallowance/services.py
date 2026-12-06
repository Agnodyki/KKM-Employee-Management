import calendar
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from salary.models import SalaryLine

from .models import DutyAssignment, DutyType


def calculate_monthly_duty_amount(duty_type, basic_pay):
    if duty_type.calculation_type == DutyType.CalculationType.FIXED:
        if duty_type.rate is None or duty_type.rate <= 0:
            raise ValidationError(
                f'{duty_type.name} has no confirmed fixed amount.'
            )
        return duty_type.rate
    if duty_type.calculation_type == DutyType.CalculationType.PERCENTAGE_BASIC:
        if duty_type.rate is None or duty_type.rate <= 0:
            raise ValidationError(
                f'{duty_type.name} has no confirmed percentage.'
            )
        return Decimal(basic_pay) * duty_type.rate / Decimal('100')
    if duty_type.calculation_type == DutyType.CalculationType.SLAB:
        slabs = list(
            duty_type.slabs.filter(minimum_basic__lte=basic_pay)
            .filter(
                Q(maximum_basic__isnull=True)
                | Q(maximum_basic__gte=basic_pay)
            )
        )
        if len(slabs) != 1:
            raise ValidationError(
                f'{duty_type.name} has no unique allowance slab for basic pay '
                f'{basic_pay}.'
            )
        if slabs[0].amount <= 0:
            raise ValidationError(
                f'{duty_type.name} has no positive amount in its matching slab.'
            )
        return Decimal(slabs[0].amount)
    raise ValidationError(
        f'{duty_type.name} has no confirmed allowance calculation type.'
    )


def build_employee_duty_allowance_lines(
    employee,
    salary_month,
    month_start,
    month_end,
    basic_pay,
    rounding_rule,
):
    from salary.services import round_to_rupee

    calendar_days = calendar.monthrange(month_start.year, month_start.month)[1]
    assignments = (
        DutyAssignment.objects.filter(
            employee=employee,
            from_date__lte=month_end,
            duty_type__active=True,
        )
        .filter(Q(to_date__isnull=True) | Q(to_date__gte=month_start))
        .filter(
            Q(duty_type__effective_from__isnull=True)
            | Q(duty_type__effective_from__lte=month_end)
        )
        .select_related('duty_type')
        .prefetch_related('duty_type__slabs')
        .order_by('duty_type__name', 'from_date', 'pk')
    )
    lines = []
    issues = []
    for assignment in assignments:
        duty_type = assignment.duty_type
        if (
            duty_type.rate_status != DutyType.RateStatus.CONFIRMED
            or duty_type.effective_from is None
            or duty_type.taxable is None
            or not duty_type.order_reference.strip()
        ):
            issues.append(
                f'{duty_type.name} allowance is not fully configured '
                '(rate, effective date, order reference, and taxable status '
                'must be confirmed).'
            )
            continue

        active_from = max(
            assignment.from_date,
            month_start,
            duty_type.effective_from,
        )
        active_to = min(assignment.to_date or month_end, month_end)
        active_days = (active_to - active_from).days + 1
        if active_days <= 0:
            continue

        try:
            monthly_amount = calculate_monthly_duty_amount(duty_type, basic_pay)
        except ValidationError as exc:
            issues.extend(exc.messages)
            continue
        amount = Decimal(monthly_amount) * Decimal(active_days) / Decimal(calendar_days)
        rounded_amount = round_to_rupee(amount, rounding_rule)
        if rounded_amount <= 0:
            issues.append(
                f'{duty_type.name} allowance for {active_days} calendar days '
                'rounds to zero; confirm the configured amount.'
            )
            continue

        if duty_type.calculation_type == DutyType.CalculationType.FIXED:
            rate_label = 'Monthly fixed amount, prorated by calendar days'
            rate = duty_type.rate
        elif duty_type.calculation_type == DutyType.CalculationType.PERCENTAGE_BASIC:
            rate_label = 'Percentage of basic pay, prorated by calendar days'
            rate = duty_type.rate
        else:
            rate_label = 'Basic-pay slab, prorated by calendar days'
            rate = monthly_amount
        lines.append(SalaryLine(
            employee=employee,
            salary_month=salary_month,
            side=SalaryLine.Side.CREDIT,
            head_name=f'Duty {assignment.pk}: {duty_type.name}'[:100],
            head_order=2,
            amount=rounded_amount,
            taxable=duty_type.taxable,
            rate_or_percentage=rate,
            rate_label=rate_label,
            calculation_snapshot={
                'duty_type_id': duty_type.pk,
                'duty_type_name': duty_type.name,
                'assignment_id': assignment.pk,
                'calculation_type': duty_type.calculation_type,
                'rate_or_slab_amount': str(rate),
                'monthly_amount_before_proration': str(monthly_amount),
                'active_from': active_from.isoformat(),
                'active_to': active_to.isoformat(),
                'active_days': active_days,
                'calendar_days': calendar_days,
                'taxable': duty_type.taxable,
                'duty_type_order_reference': duty_type.order_reference,
                'assignment_order_reference': assignment.order_reference,
            },
        ))
    return lines, issues


def current_duty_holders(as_of=None):
    from payscale.models import EmployeePayAssignment, PayMatrix
    from salary.models import SalaryConfiguration
    from salary.services import ROUNDING_MODES, round_to_rupee

    as_of = as_of or timezone.localdate()
    configuration = SalaryConfiguration.objects.filter(pk=1).first()
    rounding_rule = (
        configuration.da_rounding_rule if configuration else None
    )
    rows = []
    assignments = (
        DutyAssignment.objects.filter(
            from_date__lte=as_of,
            duty_type__active=True,
        )
        .filter(Q(to_date__isnull=True) | Q(to_date__gte=as_of))
        .select_related('employee', 'duty_type')
        .order_by('duty_type__name', 'employee__employee_code')
    )
    for assignment in assignments:
        duty_type = assignment.duty_type
        row = {
            'assignment': assignment,
            'allowance_amount': None,
            'amount_message': '',
        }
        if (
            duty_type.rate_status != DutyType.RateStatus.CONFIRMED
            or duty_type.effective_from is None
            or duty_type.taxable is None
            or not duty_type.order_reference.strip()
        ):
            row['amount_message'] = 'To be confirmed'
            rows.append(row)
            continue
        if duty_type.effective_from > as_of:
            row['amount_message'] = (
                f'Not effective until {duty_type.effective_from.isoformat()}'
            )
            rows.append(row)
            continue
        pay_assignment = (
            EmployeePayAssignment.objects.filter(
                employee=assignment.employee,
                effective_from__lte=as_of,
            )
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=as_of))
            .select_related('pay_matrix')
            .order_by('-effective_from', '-pk')
            .first()
        )
        if (
            pay_assignment is None
            or pay_assignment.pay_matrix.basic_pay is None
            or pay_assignment.pay_matrix.verification_status
            != PayMatrix.VerificationStatus.VERIFIED
        ):
            row['amount_message'] = 'Current basic pay unavailable'
            rows.append(row)
            continue
        try:
            amount = calculate_monthly_duty_amount(
                duty_type,
                pay_assignment.pay_matrix.basic_pay,
            )
            if rounding_rule not in ROUNDING_MODES:
                raise ValidationError('Configure a salary rounding rule.')
            rounded_amount = round_to_rupee(amount, rounding_rule)
            if rounded_amount <= 0:
                row['amount_message'] = 'Configured amount rounds to zero'
            else:
                row['allowance_amount'] = rounded_amount
        except ValidationError as exc:
            row['amount_message'] = '; '.join(exc.messages)
        rows.append(row)
    return rows
