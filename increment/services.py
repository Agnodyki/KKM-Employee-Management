import calendar
from dataclasses import dataclass
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.models import AuditLog, Module
from payscale.models import EmployeePayAssignment, PayMatrix

from .models import (
    AdvanceQualificationCategory,
    AdvanceIncrementRule,
    CASRecord,
    CASStageRule,
    IncrementHistory,
    IncrementRule,
    QualificationCategory,
    RuleStatus,
)


@dataclass(frozen=True)
class NextIncrementResult:
    next_increment_date: date | None
    new_basic_pay: int | None
    next_cell: PayMatrix | None
    message: str


@dataclass(frozen=True)
class CASEligibilityResult:
    earliest_eligibility_date: date | None
    message: str


def _add_months(value, months):
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def _add_years(value, years):
    year = value.year + years
    day = min(value.day, calendar.monthrange(year, value.month)[1])
    return value.replace(year=year, day=day)


def _next_scheduled_date(increment_dates, threshold):
    scheduled = []
    for year in range(threshold.year, min(threshold.year + 401, 10000)):
        for month_day in increment_dates:
            month, day = (int(part) for part in month_day.split('-'))
            if day > calendar.monthrange(year, month)[1]:
                continue
            candidate = date(year, month, day)
            if candidate >= threshold:
                scheduled.append(candidate)
        if scheduled:
            return min(scheduled)
    return None


def calculate_next_increment(
    date_of_joining,
    probation_completion_date,
    last_increment_date,
    scheme,
    qualifying_service_adjustments=0,
    *,
    assignment=None,
    as_of=None,
):
    """Calculate an increment using only the currently confirmed scheme rule."""
    if not isinstance(date_of_joining, date):
        raise TypeError('date_of_joining must be a date.')
    if qualifying_service_adjustments < 0:
        raise ValidationError('Qualifying-service adjustments cannot be negative.')
    as_of = as_of or timezone.localdate()
    rule = IncrementRule.active_for(scheme, as_of)
    if rule is None:
        return NextIncrementResult(
            None,
            None,
            None,
            f'The {scheme} increment rule is not confirmed for {as_of}.',
        )
    if not rule.increment_dates:
        return NextIncrementResult(
            None,
            None,
            None,
            'No increment dates have been configured for this rule.',
        )

    qualifying_date = _add_months(
        date_of_joining,
        rule.minimum_qualifying_service_months,
    )
    if last_increment_date:
        threshold = max(last_increment_date, as_of) + timedelta(days=1)
        increment_date = _next_scheduled_date(rule.increment_dates, threshold)
    elif rule.first_increment_on_probation_completion:
        if probation_completion_date is None:
            return NextIncrementResult(
                None,
                None,
                None,
                'A probation completion date is required by the confirmed rule.',
            )
        first_date = max(qualifying_date, probation_completion_date)
        if first_date > as_of:
            increment_date = first_date
        else:
            increment_date = _next_scheduled_date(
                rule.increment_dates,
                max(first_date, as_of + timedelta(days=1)),
            )
    else:
        increment_date = _next_scheduled_date(
            rule.increment_dates,
            max(qualifying_date, as_of + timedelta(days=1)),
        )

    if increment_date is None:
        return NextIncrementResult(
            None,
            None,
            None,
            'No valid future increment date could be found in the configured rule.',
        )
    increment_date += timedelta(days=qualifying_service_adjustments)

    if assignment is None:
        return NextIncrementResult(
            increment_date,
            None,
            None,
            'Next increment date calculated; no current pay assignment is available.',
        )

    current_cell = assignment.pay_matrix
    next_cell = PayMatrix.objects.filter(
        level_id=assignment.pay_level_id,
        cell_number=current_cell.cell_number + 1,
    ).first()
    if next_cell is None:
        return NextIncrementResult(
            increment_date,
            None,
            None,
            (
                f'No next pay matrix cell exists in level '
                f'{assignment.pay_level.level_code} after cell '
                f'{current_cell.cell_number}; the new basic pay cannot be determined.'
            ),
        )
    if next_cell.verification_status != PayMatrix.VerificationStatus.VERIFIED:
        return NextIncrementResult(
            increment_date,
            None,
            next_cell,
            (
                f'Next pay matrix cell {next_cell.cell_number} is marked To verify; '
                'the new basic pay cannot be used until it is verified.'
            ),
        )
    return NextIncrementResult(
        increment_date,
        next_cell.basic_pay,
        next_cell,
        f'Next pay matrix cell is {next_cell.cell_number}.',
    )


def _active_assignment(employee, on_date):
    return (
        EmployeePayAssignment.objects.filter(
            employee=employee,
            effective_from__lte=on_date,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=on_date))
        .select_related(
            'designation',
            'pay_level__scale_version',
            'pay_matrix__level',
        )
        .order_by('-effective_from', '-pk')
        .first()
    )


def _leave_adjustment_days(employee, start_date, end_date, qualifying_field):
    if start_date > end_date or not Module.objects.filter(
        app_label='leave',
        enabled=True,
    ).exists():
        return 0

    from leave.models import LeaveApplication, LeaveHoliday
    from leave.services import count_leave_days

    applications = (
        LeaveApplication.objects.filter(
            employee=employee,
            status=LeaveApplication.Status.SANCTIONED,
            from_date__lte=end_date,
            to_date__gte=start_date,
        )
        .select_related('leave_type')
        .order_by('from_date', 'pk')
    )
    total_days = 0
    for application in applications:
        qualifies = getattr(application.leave_type, qualifying_field)
        if qualifies is None:
            raise ValidationError(
                f'Confirm whether {application.leave_type} counts toward '
                'qualifying service before calculating eligibility.'
            )
        if qualifies:
            continue

        leave_start = max(start_date, application.from_date)
        leave_end = min(end_date, application.to_date)
        holidays = LeaveHoliday.objects.filter(
            date__gte=leave_start,
            date__lte=leave_end,
        ).values_list('date', flat=True)
        days = count_leave_days(
            leave_start,
            leave_end,
            application.leave_type.holidays_between_count,
            day_part=(
                application.day_part
                if application.from_date == application.to_date
                else None
            ),
            holiday_dates=[item.isoformat() for item in holidays],
        )
        if days != int(days):
            raise ValidationError(
                'A partial day of non-qualifying leave cannot be converted to '
                'whole qualifying-service days without a confirmed rule.'
            )
        total_days += int(days)
    return total_days


def get_employee_next_increment(employee, as_of=None):
    as_of = as_of or timezone.localdate()
    assignment = _active_assignment(employee, as_of)
    if assignment is None:
        return NextIncrementResult(
            None,
            None,
            None,
            'No pay assignment is effective on the calculation date.',
        )

    last_history = (
        IncrementHistory.objects.filter(employee=employee, date__lte=as_of)
        .order_by('-date', '-pk')
        .first()
    )
    last_increment_date = last_history.date if last_history else None
    service_start = last_increment_date or employee.date_of_joining
    adjustments = 0
    result = None
    while True:
        result = calculate_next_increment(
            employee.date_of_joining,
            employee.date_of_confirmation,
            last_increment_date,
            assignment.pay_level.scale_version.scheme,
            adjustments,
            assignment=assignment,
            as_of=as_of,
        )
        if result.next_increment_date is None:
            return result
        next_adjustments = _leave_adjustment_days(
            employee,
            service_start + timedelta(days=1),
            result.next_increment_date,
            'qualifying_for_increment',
        )
        if next_adjustments == adjustments:
            return result
        if next_adjustments < adjustments:
            raise ValidationError('Qualifying-service adjustments must not decrease.')
        adjustments = next_adjustments


def employees_with_increment_in_month(month):
    if month.day != 1:
        raise ValidationError('Select the first day of a month.')
    month_end = date(
        month.year,
        month.month,
        calendar.monthrange(month.year, month.month)[1],
    )
    employees = []
    from employee.models import Employee

    for employee in Employee.objects.filter(
        status__kind='status',
        status__code='active',
    ):
        try:
            result = get_employee_next_increment(
                employee,
                as_of=month - timedelta(days=1),
            )
        except ValidationError as exc:
            result = NextIncrementResult(None, None, None, '; '.join(exc.messages))
        if result.next_increment_date and month <= result.next_increment_date <= month_end:
            employees.append((employee, result))
    return employees


def _audit(actor, action, app_label, object_id, details):
    AuditLog.objects.create(
        actor=actor,
        action=action,
        app_label=app_label,
        object_id=str(object_id),
        details=details,
    )


def _close_assignment(assignment, effective_date, actor):
    previous_end = effective_date - timedelta(days=1)
    if assignment.effective_from > previous_end:
        raise ValidationError('No pay assignment is active before the effective date.')
    if assignment.effective_to and assignment.effective_to != previous_end:
        raise ValidationError(
            'A different pay assignment already ends around this effective date.'
        )
    if assignment.effective_to != previous_end:
        assignment.effective_to = previous_end
        assignment.save(update_fields=('effective_to',))
        _audit(
            actor,
            'payassignment.updated',
            'increment',
            assignment.pk,
            {'changed_fields': ['effective_to'], 'effective_to': previous_end.isoformat()},
        )


def _create_pay_assignment(
    employee,
    previous,
    pay_matrix,
    effective_date,
    order_reference,
    actor,
):
    _close_assignment(previous, effective_date, actor)
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=previous.designation,
        pay_level=previous.pay_level,
        pay_matrix=pay_matrix,
        effective_from=effective_date,
        order_reference=order_reference,
    )
    assignment.full_clean()
    assignment.save()
    _audit(
        actor,
        'payassignment.created',
        'increment',
        assignment.pk,
        {
            'employee_id': employee.pk,
            'effective_from': effective_date.isoformat(),
            'order_reference': order_reference,
        },
    )
    return assignment


@transaction.atomic
def apply_increment(
    employee,
    increment_date,
    actor,
    kind=IncrementHistory.Kind.ANNUAL,
    *,
    calculation_as_of=None,
):
    if kind not in (
        IncrementHistory.Kind.ANNUAL,
        IncrementHistory.Kind.STAGNATION,
    ):
        raise ValidationError('Use the corresponding service for this increment type.')
    previous = _active_assignment(employee, increment_date - timedelta(days=1))
    if previous is None:
        raise ValidationError('No pay assignment is active before the increment date.')
    scheme = previous.pay_level.scale_version.scheme
    rule = IncrementRule.active_for(scheme, increment_date)
    if rule is None:
        raise ValidationError('No confirmed increment rule is effective on this date.')
    preview = get_employee_next_increment(
        employee,
        as_of=calculation_as_of or increment_date - timedelta(days=1),
    )
    if preview.next_increment_date != increment_date:
        raise ValidationError('This date is not the employee calculated next increment date.')
    if preview.next_cell is None:
        raise ValidationError(preview.message)

    assignment = _create_pay_assignment(
        employee,
        previous,
        preview.next_cell,
        increment_date,
        rule.order_reference,
        actor,
    )
    history = IncrementHistory(
        employee=employee,
        date=increment_date,
        old_basic=previous.pay_matrix.basic_pay,
        new_basic=preview.next_cell.basic_pay,
        kind=kind,
        order_reference=rule.order_reference,
        pay_assignment=assignment,
    )
    history.full_clean()
    history.save()
    _audit(
        actor,
        'increment.applied',
        'increment',
        history.pk,
        {
            'employee_id': employee.pk,
            'date': increment_date.isoformat(),
            'old_basic': history.old_basic,
            'new_basic': history.new_basic,
            'kind': kind,
            'order_reference': history.order_reference,
        },
    )
    return history


@transaction.atomic
def apply_advance_increment(employee, qualification_category, effective_date, actor):
    if qualification_category not in AdvanceQualificationCategory.values:
        raise ValidationError('Advance increments apply only to M.Phil or PhD categories.')
    previous = _active_assignment(employee, effective_date - timedelta(days=1))
    if previous is None:
        raise ValidationError('No pay assignment is active before the effective date.')
    scheme = previous.pay_level.scale_version.scheme
    rule = AdvanceIncrementRule.active_for(
        scheme,
        qualification_category,
        effective_date,
    )
    if rule is None:
        raise ValidationError('Advance increments are OFF or not configured for this date.')

    first_cell = previous.pay_matrix.cell_number + 1
    last_cell = previous.pay_matrix.cell_number + rule.increments
    cells = {
        cell.cell_number: cell
        for cell in PayMatrix.objects.filter(
            level_id=previous.pay_level_id,
            cell_number__gte=first_cell,
            cell_number__lte=last_cell,
        )
    }
    missing = [number for number in range(first_cell, last_cell + 1) if number not in cells]
    if missing:
        raise ValidationError(
            'Missing pay matrix cell(s) '
            f'{", ".join(map(str, missing))} in level {previous.pay_level.level_code}; '
            'the advance basic pay cannot be determined.'
        )
    unverified = [
        number
        for number, cell in cells.items()
        if cell.verification_status != PayMatrix.VerificationStatus.VERIFIED
    ]
    if unverified:
        raise ValidationError(
            'Advance increments require verified pay matrix cell(s): '
            f'{", ".join(map(str, sorted(unverified)))}.'
        )

    final_cell = cells[last_cell]
    assignment = _create_pay_assignment(
        employee,
        previous,
        final_cell,
        effective_date,
        rule.order_reference,
        actor,
    )
    history = IncrementHistory(
        employee=employee,
        date=effective_date,
        old_basic=previous.pay_matrix.basic_pay,
        new_basic=final_cell.basic_pay,
        kind=IncrementHistory.Kind.ADVANCE,
        order_reference=rule.order_reference,
        pay_assignment=assignment,
    )
    history.full_clean()
    history.save()
    _audit(
        actor,
        'increment.advance_applied',
        'increment',
        history.pk,
        {
            'employee_id': employee.pk,
            'date': effective_date.isoformat(),
            'increments': rule.increments,
            'qualification_category': qualification_category,
            'order_reference': rule.order_reference,
        },
    )
    return history


@transaction.atomic
def record_cas_promotion(
    employee,
    *,
    designation,
    pay_level,
    pay_matrix,
    effective_date,
    qualification_category,
    order_reference,
    actor,
):
    if not order_reference.strip():
        raise ValidationError('A promotion order reference is required.')
    previous = _active_assignment(employee, effective_date - timedelta(days=1))
    if previous is None:
        raise ValidationError('No pay assignment is active before the promotion date.')
    if pay_level.scale_version.scheme != previous.pay_level.scale_version.scheme:
        raise ValidationError('A CAS promotion must stay within the employee pay scheme.')

    _close_assignment(previous, effective_date, actor)
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=designation,
        pay_level=pay_level,
        pay_matrix=pay_matrix,
        effective_from=effective_date,
        order_reference=order_reference,
    )
    assignment.full_clean()
    assignment.save()
    old_record = CASRecord.objects.filter(
        employee=employee,
        effective_to__isnull=True,
    ).first()
    if old_record:
        old_record.effective_to = effective_date - timedelta(days=1)
        old_record.save(update_fields=('effective_to',))
        _audit(
            actor,
            'casrecord.updated',
            'increment',
            old_record.pk,
            {
                'changed_fields': ['effective_to'],
                'effective_to': old_record.effective_to.isoformat(),
            },
        )
    record = CASRecord(
        employee=employee,
        current_level=pay_level,
        entered_current_level_date=effective_date,
        qualification_category=qualification_category,
        order_reference=order_reference,
    )
    record.full_clean()
    record.save()
    history = IncrementHistory(
        employee=employee,
        date=effective_date,
        old_basic=previous.pay_matrix.basic_pay,
        new_basic=pay_matrix.basic_pay,
        kind=IncrementHistory.Kind.PROMOTION,
        order_reference=order_reference,
        pay_assignment=assignment,
    )
    history.full_clean()
    history.save()
    _audit(
        actor,
        'payassignment.created',
        'increment',
        assignment.pk,
        {
            'employee_id': employee.pk,
            'effective_from': effective_date.isoformat(),
            'order_reference': order_reference,
        },
    )
    _audit(
        actor,
        'casrecord.created',
        'increment',
        record.pk,
        {
            'employee_id': employee.pk,
            'current_level_id': pay_level.pk,
            'entered_current_level_date': effective_date.isoformat(),
            'order_reference': order_reference,
        },
    )
    _audit(
        actor,
        'increment.promotion_recorded',
        'increment',
        history.pk,
        {
            'employee_id': employee.pk,
            'date': effective_date.isoformat(),
            'old_basic': history.old_basic,
            'new_basic': history.new_basic,
            'order_reference': order_reference,
        },
    )
    return record


def calculate_cas_eligibility(cas_record, as_of=None):
    as_of = as_of or timezone.localdate()
    rule = (
        CASStageRule.objects.filter(
            from_level=cas_record.current_level,
            qualification_category=cas_record.qualification_category,
            status=RuleStatus.CONFIRMED,
            effective_from__lte=as_of,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=as_of))
        .order_by('-effective_from', '-pk')
        .first()
    )
    if rule is None or rule.minimum_service_years is None:
        return CASEligibilityResult(None, 'CAS service requirement is to be confirmed.')
    earliest = _add_years(
        cas_record.entered_current_level_date,
        rule.minimum_service_years,
    )
    if Module.objects.filter(app_label='leave', enabled=True).exists():
        adjustments = 0
        while True:
            candidate = _add_years(
                cas_record.entered_current_level_date,
                rule.minimum_service_years,
            ) + timedelta(days=adjustments)
            next_adjustments = _leave_adjustment_days(
                cas_record.employee,
                cas_record.entered_current_level_date + timedelta(days=1),
                candidate,
                'qualifying_for_career_advancement',
            )
            if next_adjustments == adjustments:
                earliest = candidate
                break
            if next_adjustments < adjustments:
                raise ValidationError(
                    'CAS qualifying-service adjustments must not decrease.'
                )
            adjustments = next_adjustments
    return CASEligibilityResult(earliest, f'CAS rule: {rule.order_reference}')


def get_employee_increment_preview(employee, as_of=None):
    result = get_employee_next_increment(employee, as_of=as_of)
    if result.next_increment_date is None:
        return 'To be confirmed' if 'not confirmed' in result.message else result.message
    return result.next_increment_date
