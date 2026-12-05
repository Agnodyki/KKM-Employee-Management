import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import AuditLog
from employee.models import Employee

from .models import (
    CategoryRuleSet,
    EmployeeLeaveRuleSet,
    LeaveApplication,
    LeaveCombination,
    LeaveCreditRun,
    LeaveDutyDays,
    LeaveHoliday,
    LeaveLedger,
    LeaveRuleSet,
    LeaveType,
    LeaveWorkflowRole,
    RuleStatus,
)


ACTIVE_APPLICATION_STATUSES = (
    LeaveApplication.Status.APPLIED,
    LeaveApplication.Status.RECOMMENDED,
    LeaveApplication.Status.SANCTIONED,
)


def _active(queryset, on_date):
    return queryset.filter(
        effective_from__lte=on_date,
    ).filter(
        Q(effective_to__isnull=True) | Q(effective_to__gte=on_date)
    )


def _active_rule_set(rule_set, on_date):
    return (
        LeaveRuleSet.objects.filter(
            pk=rule_set.pk,
            status=RuleStatus.CONFIRMED,
            effective_from__lte=on_date,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=on_date))
        .first()
    )


def _latest_leave_type(rule_set, code, on_date):
    return (
        _active(
            LeaveType.objects.filter(
                rule_set=rule_set,
                code=code,
                status=RuleStatus.CONFIRMED,
                rule_set__status=RuleStatus.CONFIRMED,
            ),
            on_date,
        )
        .select_related('rule_set', 'debit_account')
        .order_by('-effective_from', '-pk')
        .first()
    )


def _category_rule_set(employee, on_date):
    assignment = (
        _active(
            CategoryRuleSet.objects.filter(
                category=employee.category,
                status=RuleStatus.CONFIRMED,
                rule_set__status=RuleStatus.CONFIRMED,
            ),
            on_date,
        )
        .select_related('rule_set')
        .order_by('-effective_from', '-pk')
        .first()
    )
    if not assignment or not _active_rule_set(assignment.rule_set, on_date):
        return None
    return assignment.rule_set


def _employee_rule_set(employee, on_date):
    assignment = (
        _active(
            EmployeeLeaveRuleSet.objects.filter(
                employee=employee,
                rule_set__status=RuleStatus.CONFIRMED,
            ),
            on_date,
        )
        .select_related('rule_set')
        .order_by('-effective_from', '-pk')
        .first()
    )
    if not assignment or not _active_rule_set(assignment.rule_set, on_date):
        return None
    return assignment.rule_set


def resolve_leave_type(employee, code, on_date):
    category_rule_set = _category_rule_set(employee, on_date)
    employee_rule_set = _employee_rule_set(employee, on_date)
    if not category_rule_set and not employee_rule_set:
        raise ValidationError(
            f'No confirmed leave rule set is assigned to {employee.category}.'
        )

    base_rule_set = employee_rule_set or category_rule_set
    if base_rule_set.layer == LeaveRuleSet.Layer.KALAMANDALAM:
        base_rule_set = category_rule_set
    base_type = (
        _latest_leave_type(base_rule_set, code, on_date)
        if base_rule_set
        else None
    )

    if employee_rule_set and (
        employee_rule_set.layer == LeaveRuleSet.Layer.KALAMANDALAM
    ):
        employee_special = _latest_leave_type(employee_rule_set, code, on_date)
        if employee_special:
            return employee_special

    overlays = list(
        LeaveType.objects.filter(
            code=code,
            status=RuleStatus.CONFIRMED,
            rule_set__layer=LeaveRuleSet.Layer.KALAMANDALAM,
            rule_set__status=RuleStatus.CONFIRMED,
            rule_set__priority_order__isnull=False,
        )
        .filter(
            effective_from__lte=on_date,
            rule_set__effective_from__lte=on_date,
        )
        .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=on_date))
        .filter(
            Q(rule_set__effective_to__isnull=True)
            | Q(rule_set__effective_to__gte=on_date)
        )
        .select_related('rule_set', 'debit_account')
        .order_by('rule_set__priority_order', '-effective_from', '-pk')
    )
    applicable_overlays = [
        item
        for item in overlays
        if item.applicable_categories.filter(pk=employee.category_id).exists()
    ]
    if applicable_overlays:
        best_priority = applicable_overlays[0].rule_set.priority_order
        best = [
            item
            for item in applicable_overlays
            if item.rule_set.priority_order == best_priority
        ]
        best_rule_sets = {item.rule_set_id for item in best}
        if len(best_rule_sets) > 1:
            raise ValidationError(
                f'Multiple Kalamandalam rules have the same priority for {code}.'
            )
        return best[0]

    if base_type is None and employee_rule_set:
        base_type = _latest_leave_type(employee_rule_set, code, on_date)
    if base_type is None:
        raise ValidationError(
            f'No confirmed {code} rule is effective for {on_date:%d %b %Y}.'
        )
    return base_type


def count_leave_days(
    start,
    end,
    holidays_between_count,
    day_part=None,
    holiday_dates=None,
):
    if end < start:
        raise ValidationError('Leave end date cannot be before start date.')
    if holidays_between_count is None:
        raise ValidationError('Confirm whether holidays count for this leave type.')
    if day_part not in (None, LeaveApplication.DayPart.FULL_DAY):
        if start != end:
            raise ValidationError('A half-day application must cover one date.')
        if (
            not holidays_between_count
            and (
                LeaveHoliday.objects.filter(date=start).exists()
                if holiday_dates is None
                else start.isoformat() in holiday_dates
            )
        ):
            return Decimal('0')
        return Decimal('0.5')
    days = (end - start).days + 1
    if holidays_between_count:
        return Decimal(days)
    if holiday_dates is None:
        excluded_dates = set(
            LeaveHoliday.objects.filter(
                date__gte=start,
                date__lte=end,
            ).values_list('date', flat=True)
        )
    else:
        excluded_dates = {
            date.fromisoformat(item)
            for item in holiday_dates
            if start <= date.fromisoformat(item) <= end
        }
    return Decimal(days - len(excluded_dates))


def get_leave_balance(employee, leave_code, as_of=None):
    entries = LeaveLedger.objects.filter(
        employee=employee,
        leave_type__code=leave_code,
    )
    if as_of:
        entries = entries.filter(effective_date__lte=as_of)
    return entries.aggregate(total=Sum('amount'))['total'] or Decimal('0')


def _combination_rule(first, second, on_date):
    return (
        _active(
            LeaveCombination.objects.filter(
                status=RuleStatus.CONFIRMED,
            ).filter(
                Q(leave_type=first, related_leave_type=second)
                | Q(leave_type=second, related_leave_type=first)
            ),
            on_date,
        )
        .order_by('-effective_from', '-pk')
        .first()
    )


def _eligibility_issues(employee, leave_type):
    issues = []
    if not leave_type.applicable_categories.filter(pk=employee.category_id).exists():
        issues.append('The leave type is not configured for this employee category.')
    if leave_type.all_sexes is None:
        issues.append('The applicable sex rule is not confirmed.')
    elif not leave_type.all_sexes and not leave_type.applicable_sexes.filter(
        pk=employee.sex_id,
    ).exists():
        issues.append('The leave type is not configured for this employee sex.')
    return issues


def check_leave_application(application):
    issues = []
    if not application.leave_type_id or not application.employee_id:
        return ['Select an employee and leave type before checking the application.'], None
    requested_end = application.approved_to_date or application.to_date
    if requested_end < application.from_date:
        return ['End date cannot be before start date.'], None

    try:
        current_rule = resolve_leave_type(
            application.employee,
            application.leave_type.code,
            application.from_date,
        )
    except ValidationError as exc:
        return exc.messages, None
    if current_rule.pk != application.leave_type_id:
        issues.append(
            f'Select the effective rule version: {current_rule.rule_set.name} '
            f'from {current_rule.effective_from:%d %b %Y}.'
        )
    rule = current_rule
    issues.extend(_eligibility_issues(application.employee, rule))
    if rule.unit == LeaveType.Unit.WHOLE and (
        application.day_part != LeaveApplication.DayPart.FULL_DAY
    ):
        issues.append('This leave type does not allow half-day applications.')
    try:
        days = count_leave_days(
            application.from_date,
            requested_end,
            rule.holidays_between_count,
            application.day_part,
        )
    except ValidationError as exc:
        issues.extend(exc.messages)
        days = None
    if days is not None and days <= 0:
        issues.append('The application contains no leave days after holidays are excluded.')
    if days is not None:
        if rule.minimum_days_per_application is not None:
            if days < rule.minimum_days_per_application:
                issues.append(
                    f'The minimum application is '
                    f'{rule.minimum_days_per_application} days.'
                )
        if rule.maximum_days_per_application is not None:
            if days > rule.maximum_days_per_application:
                issues.append(
                    f'The maximum application is '
                    f'{rule.maximum_days_per_application} days.'
                )
        if rule.maximum_at_a_time is not None and days > rule.maximum_at_a_time:
            issues.append(
                f'This exceeds the maximum of {rule.maximum_at_a_time} days at a time.'
            )

        if rule.balance_tracked:
            if not rule.debit_account_id or rule.debit_ratio is None:
                issues.append('The leave debit account and ratio are not configured.')
            else:
                debit_days = days * rule.debit_ratio
                try:
                    debit_account = resolve_leave_type(
                        application.employee,
                        rule.debit_account.code,
                        application.from_date,
                    )
                except ValidationError as exc:
                    issues.extend(exc.messages)
                    debit_account = None
                balance = (
                    get_leave_balance(
                        application.employee,
                        rule.debit_account.code,
                        application.from_date,
                    )
                    if debit_account
                    else Decimal('0')
                )
                if debit_days > balance:
                    issues.append(
                        f'Insufficient {rule.debit_account.name} balance: '
                        f'{balance} available, {debit_days} required.'
                    )

        if rule.maximum_whole_service is not None:
            previously_taken = (
                LeaveApplication.objects.filter(
                    employee=application.employee,
                    leave_type__code=rule.code,
                    status=LeaveApplication.Status.SANCTIONED,
                )
                .exclude(pk=application.pk)
                .aggregate(total=Sum('approved_days'))['total']
                or Decimal('0')
            )
            if previously_taken + days > rule.maximum_whole_service:
                issues.append(
                    'This application exceeds the whole-service maximum of '
                    f'{rule.maximum_whole_service} days.'
                )

    existing = LeaveApplication.objects.filter(
        employee=application.employee,
        status__in=ACTIVE_APPLICATION_STATUSES,
        from_date__lte=requested_end,
        to_date__gte=application.from_date,
    ).exclude(pk=application.pk)
    if days is not None:
        for other in existing.select_related('leave_type'):
            other_end = other.approved_to_date or other.to_date
            combination = _combination_rule(
                rule,
                other.leave_type,
                application.from_date,
            )
            overlaps = (
                other.from_date <= requested_end
                and other_end >= application.from_date
            )
            if overlaps and (
                combination is None
                or combination.may_be_taken_together is not True
            ):
                issues.append(
                    f'This period overlaps another {other.leave_type.name} '
                    'application without a confirmed combination rule.'
                )

    adjacent = LeaveApplication.objects.filter(
        employee=application.employee,
        status__in=ACTIVE_APPLICATION_STATUSES,
    ).exclude(pk=application.pk).select_related('leave_type')
    for other in adjacent:
        if (
            (other.approved_to_date or other.to_date) + timedelta(days=1)
            == application.from_date
            or requested_end + timedelta(days=1) == other.from_date
        ):
            combination = _combination_rule(rule, other.leave_type, application.from_date)
            if (
                combination is None
                or combination.may_be_in_continuation is not True
            ):
                issues.append(
                    f'This application continues another {other.leave_type.name} '
                    'period without a confirmed continuation rule.'
                )
    if rule.certificate_required and not application.attachment:
        issues.append('This leave type requires a supporting certificate or order.')
    if days is not None:
        for check_date in (
            application.from_date + timedelta(days=offset)
            for offset in range((requested_end - application.from_date).days + 1)
        ):
            try:
                effective = resolve_leave_type(
                    application.employee,
                    rule.code,
                    check_date,
                )
            except ValidationError as exc:
                issues.extend(exc.messages)
                break
            if effective.pk != rule.pk:
                issues.append(
                    'The leave rule changes within this application; split it into '
                    'separate applications.'
                )
                break
    return list(dict.fromkeys(issues)), days


def _has_workflow_role(actor, role):
    if actor.is_superuser:
        return True
    return LeaveWorkflowRole.objects.filter(
        role=role,
        group__user=actor,
    ).exists()


def _audit(actor, action, obj, details=None):
    AuditLog.objects.create(
        actor=actor,
        action=action,
        app_label='leave',
        object_id=str(obj.pk),
        details=details or {},
    )


@transaction.atomic
def transition_leave_application(
    application,
    target_status,
    actor,
    *,
    override_reason='',
    approved_to_date=None,
):
    application = LeaveApplication.objects.select_for_update().get(pk=application.pk)
    allowed = {
        LeaveApplication.Status.RECOMMENDED: (
            LeaveApplication.Status.APPLIED,
            LeaveWorkflowRole.Role.RECOMMENDER,
        ),
        LeaveApplication.Status.SANCTIONED: (
            LeaveApplication.Status.RECOMMENDED,
            LeaveWorkflowRole.Role.SANCTIONER,
        ),
        LeaveApplication.Status.REJECTED: (
            (
                LeaveApplication.Status.APPLIED,
                LeaveApplication.Status.RECOMMENDED,
            ),
            LeaveWorkflowRole.Role.SANCTIONER,
        ),
        LeaveApplication.Status.CANCELLED: (
            (
                LeaveApplication.Status.APPLIED,
                LeaveApplication.Status.RECOMMENDED,
                LeaveApplication.Status.SANCTIONED,
            ),
            LeaveWorkflowRole.Role.SANCTIONER,
        ),
    }
    if target_status not in allowed:
        raise ValidationError('Select a valid leave application workflow action.')
    previous_status = application.status
    prior_status, role = allowed[target_status]
    prior_statuses = prior_status if isinstance(prior_status, tuple) else (prior_status,)
    if application.status not in prior_statuses:
        raise ValidationError(
            f'A {application.status} application cannot be changed to {target_status}.'
        )
    if not _has_workflow_role(actor, role):
        raise ValidationError(
            f'You are not assigned the {role} role for leave applications.'
        )

    now = timezone.now()
    updates = {'status': target_status, 'updated_at': now}
    if target_status == LeaveApplication.Status.RECOMMENDED:
        updates.update(recommended_by=actor, recommended_at=now)
    elif target_status == LeaveApplication.Status.REJECTED:
        if not override_reason.strip():
            raise ValidationError('Enter a reason for rejecting the application.')
        updates.update(rejected_by=actor, rejected_at=now)
    elif target_status == LeaveApplication.Status.CANCELLED:
        if not override_reason.strip():
            raise ValidationError('Enter a reason for cancelling the application.')
        if application.status == LeaveApplication.Status.SANCTIONED:
            debit = application.ledger_entries.filter(
                entry_type__in=(
                    LeaveLedger.EntryType.LEAVE_TAKEN,
                    LeaveLedger.EntryType.COMMUTATION,
                ),
            ).order_by('-pk').first()
            if debit:
                LeaveLedger.objects.create(
                    employee=application.employee,
                    leave_type=debit.leave_type,
                    effective_date=now.date(),
                    entry_type=LeaveLedger.EntryType.REVERSAL,
                    amount=-debit.amount,
                    application=application,
                    source_key=f'application:{application.pk}:cancel',
                    reason='Reversal for cancelled leave application',
                    created_by=actor,
                )
        updates.update(cancelled_by=actor, cancelled_at=now)
    elif target_status == LeaveApplication.Status.SANCTIONED:
        if approved_to_date:
            if approved_to_date < application.from_date or (
                approved_to_date > application.to_date
            ):
                raise ValidationError(
                    'Approved end date must be within the requested leave dates.'
                )
            application.approved_to_date = approved_to_date
            application.to_date = approved_to_date
            updates['approved_to_date'] = approved_to_date
        issues, days = check_leave_application(application)
        if issues and not override_reason.strip():
            raise ValidationError(issues)
        if days is None or days <= 0:
            raise ValidationError(
                'The approved leave period must contain at least one leave day.'
            )
        rule = resolve_leave_type(
            application.employee,
            application.leave_type.code,
            application.from_date,
        )
        approved_days = days
        if rule.balance_tracked:
            debit_days = days * rule.debit_ratio
            debit_account = resolve_leave_type(
                application.employee,
                rule.debit_account.code,
                application.from_date,
            )
            entry_type = LeaveLedger.EntryType.LEAVE_TAKEN
            if rule.code == 'commuted':
                entry_type = LeaveLedger.EntryType.COMMUTATION
            LeaveLedger.objects.create(
                employee=application.employee,
                leave_type=debit_account,
                effective_date=application.from_date,
                entry_type=entry_type,
                amount=-debit_days,
                application=application,
                source_key=f'application:{application.pk}:debit',
                reason=application.reason,
                created_by=actor,
            )
        excluded_holiday_dates = []
        if not rule.holidays_between_count:
            excluded_holiday_dates = [
                item.isoformat()
                for item in LeaveHoliday.objects.filter(
                    date__gte=application.from_date,
                    date__lte=application.approved_to_date or application.to_date,
                ).order_by('date').values_list('date', flat=True)
            ]
        updates.update(
            sanctioned_by=actor,
            sanctioned_at=now,
            approved_days=approved_days,
            validation_issues=issues,
            rule_snapshot={
                'leave_type_id': rule.pk,
                'leave_type_code': rule.code,
                'leave_type_name': rule.name,
                'rule_set': rule.rule_set.name,
                'rule_effective_from': rule.effective_from.isoformat(),
                'order_reference': rule.order_reference,
                'pay_effect': rule.pay_effect,
                'half_pay_basis': rule.half_pay_basis,
                'holidays_between_count': rule.holidays_between_count,
                'excluded_holiday_dates': excluded_holiday_dates,
                'balance_tracked': rule.balance_tracked,
                'debit_account_code': (
                    rule.debit_account.code if rule.debit_account_id else None
                ),
                'debit_ratio': (
                    str(rule.debit_ratio) if rule.debit_ratio is not None else None
                ),
                'requested_days': str(days),
                'approved_days': str(approved_days),
                'approved_to_date': (
                    application.approved_to_date.isoformat()
                    if application.approved_to_date
                    else None
                ),
            },
            override_reason=override_reason.strip(),
        )
    LeaveApplication.objects.filter(pk=application.pk).update(**updates)
    application.refresh_from_db()
    _audit(
        actor,
        f'leave.application.{target_status}',
        application,
        {
            'previous_status': previous_status,
            'status': target_status,
            'override_reason': override_reason.strip(),
            'validation_issues': application.validation_issues,
        },
    )
    return application


def _anniversary_dates(employee, start, end):
    dates = []
    first_anniversary_year = max(start.year, employee.date_of_joining.year + 1)
    for year in range(first_anniversary_year, end.year + 1):
        try:
            anniversary = date(
                year,
                employee.date_of_joining.month,
                employee.date_of_joining.day,
            )
        except ValueError as exc:
            raise ValidationError(
                f'Confirm the anniversary date for {employee.employee_code}; '
                'the joining date falls on February 29.'
            ) from exc
        if employee.date_of_joining < anniversary and start <= anniversary <= end:
            dates.append(anniversary)
    return dates


def _configured_dates(patterns, start, end):
    dates = []
    for pattern in patterns:
        try:
            month_text, day_text = pattern.split('-', maxsplit=1)
            month, day = int(month_text), int(day_text)
        except (AttributeError, TypeError, ValueError):
            raise ValidationError(
                'Credit dates must use MM-DD format, for example 01-01.'
            )
        for year in range(start.year, end.year + 1):
            try:
                credit_date = date(year, month, day)
            except ValueError:
                continue
            if start <= credit_date <= end:
                dates.append(credit_date)
    return sorted(set(dates))


def _eligible_for_leave_type(employee, leave_type):
    if not leave_type.applicable_categories.filter(pk=employee.category_id).exists():
        return False
    if leave_type.all_sexes is False and not leave_type.applicable_sexes.filter(
        pk=employee.sex_id,
    ).exists():
        return False
    return leave_type.all_sexes is True


def _configured_leave_codes(employee, on_date):
    category_rule_set = _category_rule_set(employee, on_date)
    employee_rule_set = _employee_rule_set(employee, on_date)
    if not category_rule_set and not employee_rule_set:
        raise ValidationError(
            f'No confirmed leave rule set is assigned to {employee.category}.'
        )

    selected_rule_set = employee_rule_set or category_rule_set
    base_rule_set = (
        category_rule_set
        if selected_rule_set.layer == LeaveRuleSet.Layer.KALAMANDALAM
        else selected_rule_set
    )
    rule_set_ids = {base_rule_set.pk} if base_rule_set else set()
    if (
        employee_rule_set
        and employee_rule_set.layer == LeaveRuleSet.Layer.KALAMANDALAM
    ):
        rule_set_ids.add(employee_rule_set.pk)

    overlays = LeaveType.objects.filter(
        rule_set__layer=LeaveRuleSet.Layer.KALAMANDALAM,
        rule_set__status=RuleStatus.CONFIRMED,
        rule_set__effective_from__lte=on_date,
        status=RuleStatus.CONFIRMED,
        effective_from__lte=on_date,
        applicable_categories=employee.category,
    ).filter(
        Q(rule_set__effective_to__isnull=True)
        | Q(rule_set__effective_to__gte=on_date)
    ).filter(
        Q(effective_to__isnull=True) | Q(effective_to__gte=on_date)
    )
    rule_set_ids.update(overlays.values_list('rule_set_id', flat=True))

    return set(
        _active(
            LeaveType.objects.filter(
                rule_set_id__in=rule_set_ids,
                status=RuleStatus.CONFIRMED,
                rule_set__status=RuleStatus.CONFIRMED,
                applicable_categories=employee.category,
            ),
            on_date,
        )
        .values_list('code', flat=True)
        .distinct()
    )


def _leave_credit_dates(leave_type, employee, start, end):
    if leave_type.credit_rule in {
        LeaveType.CreditRule.FIXED_CALENDAR_YEAR,
        LeaveType.CreditRule.FIXED_FINANCIAL_YEAR,
    }:
        return _configured_dates(leave_type.credit_dates, start, end)
    if leave_type.credit_rule == LeaveType.CreditRule.COMPLETED_SERVICE_YEAR:
        return _anniversary_dates(employee, start, end)
    return []


@transaction.atomic
def process_leave_period(period_start, period_end, kind, actor):
    if period_end < period_start:
        raise ValidationError('Period end cannot be before period start.')
    if kind not in LeaveCreditRun.Kind.values:
        raise ValidationError('Choose a year-end or half-year processing period.')
    existing = LeaveCreditRun.objects.filter(
        period_start=period_start,
        period_end=period_end,
        kind=kind,
    ).first()
    if existing:
        raise ValidationError(
            'This leave period has already been processed; use a correction entry '
            'rather than applying credits twice.'
        )
    run = LeaveCreditRun.objects.create(
        period_start=period_start,
        period_end=period_end,
        kind=kind,
        processed_by=actor,
    )
    credited = 0
    lapsed = 0
    issues = []
    employees = Employee.objects.filter(
        date_of_joining__lte=period_end,
    ).exclude(status__code__in=('retired', 'transferred')).select_related(
        'category',
        'sex',
        'status',
    )
    for employee in employees:
        try:
            codes = _configured_leave_codes(employee, period_end)
        except ValidationError as exc:
            issues.extend(
                f'{employee.employee_code}: {message}'
                for message in exc.messages
            )
            continue
        for code in sorted(codes):
            try:
                leave_type = resolve_leave_type(employee, code, period_end)
            except ValidationError as exc:
                issues.extend(
                    f'{employee.employee_code}: {message}'
                    for message in exc.messages
                )
                continue
            if not _eligible_for_leave_type(employee, leave_type):
                continue
            if (
                kind == LeaveCreditRun.Kind.HALF_YEAR
                and leave_type.credit_rule == LeaveType.CreditRule.NONE
            ):
                continue
            credit_count = 0
            credit_events = []
            if leave_type.credit_rule == LeaveType.CreditRule.DUTY_DAYS:
                duty_record = LeaveDutyDays.objects.filter(
                    employee=employee,
                    period_start=period_start,
                    period_end=period_end,
                ).first()
                if not duty_record:
                    issues.append(
                        f'{employee.employee_code}: no duty-day record for '
                        f'{leave_type.name}.'
                    )
                    continue
                if not leave_type.duty_days_required or leave_type.credit_amount is None:
                    issues.append(
                        f'{employee.employee_code}: duty-credit rule for '
                        f'{leave_type.name} is incomplete.'
                    )
                    continue
                credit_count = int(
                    duty_record.duty_days // leave_type.duty_days_required
                )
                if credit_count:
                    credit_events = [(period_end, credit_count)]
            elif leave_type.credit_rule in {
                LeaveType.CreditRule.FIXED_CALENDAR_YEAR,
                LeaveType.CreditRule.FIXED_FINANCIAL_YEAR,
                LeaveType.CreditRule.COMPLETED_SERVICE_YEAR,
            }:
                try:
                    dates = _leave_credit_dates(
                        leave_type,
                        employee,
                        period_start,
                        period_end,
                    )
                except ValidationError as exc:
                    issues.extend(
                        f'{employee.employee_code}: {message}'
                        for message in exc.messages
                    )
                    continue
                dates = [
                    credit_date
                    for credit_date in dates
                    if credit_date >= employee.date_of_joining
                ]
                credit_count = len(dates)
                credit_events = [(credit_date, 1) for credit_date in dates]
            if credit_count and leave_type.credit_amount is None:
                issues.append(
                    f'{employee.employee_code}: credit amount for '
                    f'{leave_type.name} is missing.'
                )
                continue
            for credit_date, occurrence_count in credit_events:
                source_key = (
                    f'credit:{employee.pk}:{code}:{credit_date.isoformat()}'
                )
                if LeaveLedger.objects.filter(
                    employee=employee,
                    leave_type__code=code,
                    source_key=source_key,
                ).exists():
                    continue
                amount = leave_type.credit_amount * occurrence_count
                balance = get_leave_balance(
                    employee,
                    code,
                    credit_date,
                )
                if leave_type.maximum_balance is not None:
                    amount = min(
                        amount,
                        max(Decimal('0'), leave_type.maximum_balance - balance),
                    )
                if amount > 0:
                    LeaveLedger.objects.create(
                        employee=employee,
                        leave_type=leave_type,
                        effective_date=credit_date,
                        entry_type=LeaveLedger.EntryType.ANNUAL_CREDIT,
                        amount=amount,
                        credit_run=run,
                        source_key=source_key,
                        reason=f'{run.get_kind_display()} leave credit',
                        created_by=actor,
                    )
                    credited += 1

            if kind == LeaveCreditRun.Kind.YEAR_END:
                balance = get_leave_balance(employee, code, period_end)
                if balance > 0 and not leave_type.carry_forward_rule:
                    issues.append(
                        f'{employee.employee_code}: carry-forward rule for '
                        f'{leave_type.name} is not configured.'
                    )
                    continue
                excess = Decimal('0')
                if (
                    balance > 0
                    and leave_type.carry_forward_rule == LeaveType.CarryForward.LAPSE
                ):
                    excess = balance
                elif (
                    balance > 0
                    and leave_type.carry_forward_rule == LeaveType.CarryForward.CARRY
                ):
                    allowed_balance = leave_type.maximum_carry_forward
                    if allowed_balance is None:
                        allowed_balance = leave_type.maximum_balance
                    if allowed_balance is not None:
                        excess = max(Decimal('0'), balance - allowed_balance)
                if excess > 0:
                    LeaveLedger.objects.create(
                        employee=employee,
                        leave_type=leave_type,
                        effective_date=period_end,
                        entry_type=LeaveLedger.EntryType.LAPSE,
                        amount=-excess,
                        credit_run=run,
                        source_key=f'run:{run.pk}:{employee.pk}:{code}:lapse',
                        reason='Year-end leave lapse or excess carry-forward',
                        created_by=actor,
                    )
                    lapsed += 1
    if issues:
        raise ValidationError(issues)
    run.result = {
        'credited_rows': credited,
        'lapsed_rows': lapsed,
        'issues': issues,
    }
    run.save(update_fields=('result',))
    _audit(
        actor,
        'leave.period.processed',
        run,
        {
            'period_start': period_start.isoformat(),
            'period_end': period_end.isoformat(),
            'kind': kind,
            **run.result,
        },
    )
    return run


def salary_leave_adjustments(employee, month_start, month_end):
    adjustments = {
        'no_pay_days': Decimal('0'),
        'half_pay_days': Decimal('0'),
        'half_pay_adjustments': [],
        'application_ids': [],
        'issues': [],
    }
    applications = LeaveApplication.objects.filter(
        employee=employee,
        status=LeaveApplication.Status.SANCTIONED,
        from_date__lte=month_end,
    ).filter(
        Q(approved_to_date__isnull=True, to_date__gte=month_start)
        | Q(approved_to_date__gte=month_start)
    ).order_by('from_date', 'pk')
    for application in applications:
        snapshot = application.rule_snapshot
        pay_effect = snapshot.get('pay_effect')
        holidays_count = snapshot.get('holidays_between_count')
        if pay_effect not in LeaveType.PayEffect.values or holidays_count is None:
            adjustments['issues'].append(
                f'Approved leave application {application.pk} has no valid '
                'pay-effect snapshot.'
            )
            continue
        range_start = max(application.from_date, month_start)
        application_end = application.approved_to_date or application.to_date
        range_end = min(application_end, month_end)
        if range_end < range_start:
            continue
        try:
            days = count_leave_days(
                range_start,
                range_end,
                holidays_count,
                holiday_dates=snapshot.get('excluded_holiday_dates'),
            )
        except ValidationError as exc:
            adjustments['issues'].extend(exc.messages)
            continue
        if pay_effect == LeaveType.PayEffect.NO_PAY:
            adjustments['no_pay_days'] += days
        elif pay_effect == LeaveType.PayEffect.HALF_PAY:
            basis = snapshot.get('half_pay_basis')
            if basis not in LeaveType.HalfPayBasis.values:
                adjustments['issues'].append(
                    f'Approved leave application {application.pk} has no valid '
                    'half-pay basis snapshot.'
                )
                continue
            adjustments['half_pay_days'] += days
            adjustments['half_pay_adjustments'].append({
                'days': days,
                'basis': basis,
                'basis_name': dict(LeaveType.HalfPayBasis.choices)[basis],
                'application_id': application.pk,
            })
        adjustments['application_ids'].append(application.pk)
    return adjustments


def _days_inclusive(start, end):
    return (end - start).days + 1
