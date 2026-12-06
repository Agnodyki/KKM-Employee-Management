from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from openpyxl import Workbook, load_workbook

from core.models import AuditLog, Module
from employee.models import (
    Department,
    Designation as EmployeeDesignation,
    Employee,
    EmployeeOption,
)
from leave.imports import LEAVE_RULE_HEADERS, save_leave_rules, validate_leave_workbook
from leave.models import (
    CategoryRuleSet,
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
from leave.reports import (
    employee_leave_balance_excel,
    leave_register_excel,
    month_wise_leave_summary_excel,
)
from leave.services import (
    check_leave_application,
    count_leave_days,
    get_leave_balance,
    process_leave_period,
    resolve_leave_type,
    salary_leave_adjustments,
    transition_leave_application,
)
from payscale.models import (
    DARate,
    Designation as PayDesignation,
    EmployeePayAssignment,
    PayLevel,
    PayMatrix,
    PayScaleVersion,
    PayScheme,
)
from salary.models import (
    SalaryConfiguration,
    SalaryLine,
    SalaryMonth,
)
from salary.services import get_month_totals, process_salary_month


@pytest.fixture
def leave_context(db):
    options = {}
    for kind, code, label in (
        ('salutation', 'mr', 'Mr.'),
        ('sex', 'female', 'Female'),
        ('sex', 'male', 'Male'),
        ('category', 'teaching', 'Teaching'),
        ('category', 'ministerial', 'Ministerial'),
        ('status', 'active', 'Active'),
        ('status', 'retired', 'Retired'),
        ('status', 'transferred', 'Transferred'),
    ):
        options[code], _created = EmployeeOption.objects.get_or_create(
            kind=kind,
            code=code,
            defaults={'label': label},
        )
    department = Department.objects.create(name='Synthetic Leave Department')
    designation = EmployeeDesignation.objects.create(
        name='Synthetic Leave Officer',
    )
    actor = get_user_model().objects.create_user(
        username='synthetic-leave-admin',
        is_staff=True,
        is_superuser=True,
    )
    base_rule_set = LeaveRuleSet(
        name='Synthetic Kerala leave rules',
        layer=LeaveRuleSet.Layer.KERALA,
        priority_order=10,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic test leave order',
        status=RuleStatus.CONFIRMED,
    )
    base_rule_set.full_clean()
    base_rule_set.save()
    mapping = CategoryRuleSet(
        category=options['teaching'],
        rule_set=base_rule_set,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic test category mapping',
        status=RuleStatus.CONFIRMED,
    )
    mapping.full_clean()
    mapping.save()
    return {
        'options': options,
        'department': department,
        'designation': designation,
        'actor': actor,
        'base_rule_set': base_rule_set,
    }


def create_employee(context, code='TEST-LEAVE-001', category='teaching'):
    return Employee.objects.create(
        employee_code=code,
        salutation=context['options']['mr'],
        name=f'Synthetic Employee {code}',
        date_of_birth=date(1988, 3, 5),
        sex=context['options']['female'],
        date_of_joining=date(2020, 1, 1),
        category=context['options'][category],
        designation=context['designation'],
        department=context['department'],
        status=context['options']['active'],
    )


def create_leave_type(
    context,
    code='earned',
    *,
    rule_set=None,
    effective_from=date(2020, 1, 1),
    balance_tracked=False,
    holidays_between_count=True,
    credit_rule=LeaveType.CreditRule.NONE,
    credit_amount=None,
    credit_dates=None,
    duty_days_required=None,
    carry_forward_rule=LeaveType.CarryForward.CARRY,
    maximum_at_a_time=None,
    maximum_balance=None,
    maximum_carry_forward=None,
    pay_effect=LeaveType.PayEffect.FULL_PAY,
    half_pay_basis='',
):
    rule_set = rule_set or context['base_rule_set']
    leave_type = LeaveType(
        rule_set=rule_set,
        code=code,
        name=f'Synthetic {code} leave',
        all_sexes=True,
        unit=LeaveType.Unit.HALF,
        holidays_between_count=holidays_between_count,
        balance_tracked=balance_tracked,
        credit_rule=credit_rule,
        credit_amount=credit_amount,
        credit_dates=credit_dates or [],
        duty_days_required=duty_days_required,
        maximum_balance=maximum_balance,
        maximum_at_a_time=maximum_at_a_time,
        carry_forward_rule=carry_forward_rule,
        maximum_carry_forward=maximum_carry_forward,
        pay_effect=pay_effect,
        half_pay_basis=half_pay_basis,
        qualifying_for_increment=True,
        qualifying_for_career_advancement=True,
        qualifying_for_probation=True,
        certificate_required=False,
        minimum_days_per_application=Decimal('1'),
        maximum_days_per_application=Decimal('31'),
        encashable=False,
        effective_from=effective_from,
        order_reference=f'Synthetic {code} leave order',
        status=RuleStatus.TO_CONFIRM,
    )
    leave_type.save()
    leave_type.applicable_categories.set([context['options']['teaching']])
    if balance_tracked:
        leave_type.debit_account = leave_type
        leave_type.debit_ratio = Decimal('1')
    leave_type.status = RuleStatus.CONFIRMED
    leave_type.full_clean()
    leave_type.save()
    return leave_type


def create_ledger_entry(context, employee, leave_type, amount, entry_type):
    return LeaveLedger.objects.create(
        employee=employee,
        leave_type=leave_type,
        effective_date=date(2025, 1, 1),
        entry_type=entry_type,
        amount=Decimal(amount),
        reason='Synthetic test ledger entry',
        created_by=context['actor'],
    )


def create_application(employee, leave_type, start, end, reason='Synthetic leave request'):
    return LeaveApplication.objects.create(
        employee=employee,
        leave_type=leave_type,
        from_date=start,
        to_date=end,
        reason=reason,
    )


@pytest.mark.django_db
def test_leave_module_and_seeded_rules_are_disabled_and_unconfirmed():
    module = Module.objects.get(app_label='leave')
    superuser = get_user_model().objects.create_superuser(
        username='synthetic-disabled-module-admin',
        email='disabled@example.test',
        password='synthetic-test-password',
    )
    request = RequestFactory().get('/admin/')
    request.user = superuser
    leave_type_admin = admin.site._registry[LeaveType]
    rule_sets = list(LeaveRuleSet.objects.all())

    assert module.enabled is False
    assert not leave_type_admin.has_module_permission(request)
    assert not leave_type_admin.has_add_permission(request)
    assert module.depends_on == ['core', 'employee']
    assert len(rule_sets) == 3
    assert LeaveType.objects.count() == 42
    assert all(rule.status == RuleStatus.TO_CONFIRM for rule in rule_sets)
    assert all(rule.priority_order is None for rule in rule_sets)
    assert all(not rule.order_reference for rule in rule_sets)
    assert all(
        rule.status == RuleStatus.TO_CONFIRM
        and not rule.effective_from
        and not rule.order_reference
        and not rule.credit_rule
        and not rule.pay_effect
        and rule.credit_amount is None
        and rule.maximum_balance is None
        and not rule.applicable_categories.exists()
        for rule in LeaveType.objects.all()
    )
    assert CategoryRuleSet.objects.count() == 2
    assert not CategoryRuleSet.objects.exclude(
        rule_set__isnull=True,
    ).exists()


@pytest.mark.django_db
def test_leave_balance_is_the_sum_of_immutable_ledger_entries(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(
        leave_context,
        balance_tracked=True,
    )
    create_ledger_entry(
        leave_context,
        employee,
        leave_type,
        '8',
        LeaveLedger.EntryType.OPENING_BALANCE,
    )
    later_debit = LeaveLedger.objects.create(
        employee=employee,
        leave_type=leave_type,
        effective_date=date(2025, 2, 1),
        entry_type=LeaveLedger.EntryType.LEAVE_TAKEN,
        amount=Decimal('-2'),
        reason='Synthetic leave debit',
        created_by=leave_context['actor'],
    )

    assert get_leave_balance(employee, leave_type.code) == Decimal('6')
    assert get_leave_balance(
        employee,
        leave_type.code,
        date(2025, 1, 31),
    ) == Decimal('8')
    with pytest.raises(ValidationError, match='immutable'):
        later_debit.save()
    assert AuditLog.objects.filter(action='leave.ledger.entry_created').count() == 2


@pytest.mark.django_db
def test_kalamandalam_rule_overrides_base_and_falls_back_when_absent(leave_context):
    employee = create_employee(leave_context)
    base = create_leave_type(leave_context, 'earned')
    special_rule_set = LeaveRuleSet.objects.create(
        name='Synthetic Kalamandalam special rules',
        layer=LeaveRuleSet.Layer.KALAMANDALAM,
        priority_order=1,
        effective_from=date(2024, 1, 1),
        order_reference='Synthetic university order',
        status=RuleStatus.CONFIRMED,
    )
    special = create_leave_type(
        leave_context,
        'earned',
        rule_set=special_rule_set,
        effective_from=date(2024, 1, 1),
    )
    fallback = create_leave_type(leave_context, 'study')

    assert resolve_leave_type(employee, 'earned', date(2025, 1, 1)) == special
    assert resolve_leave_type(employee, 'study', date(2025, 1, 1)) == fallback
    assert base != special


@pytest.mark.django_db
def test_application_checks_balance_and_maximum_days(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(
        leave_context,
        balance_tracked=True,
        maximum_at_a_time=Decimal('3'),
    )
    create_ledger_entry(
        leave_context,
        employee,
        leave_type,
        '3',
        LeaveLedger.EntryType.OPENING_BALANCE,
    )
    application = create_application(
        employee,
        leave_type,
        date(2025, 3, 1),
        date(2025, 3, 4),
    )

    issues, days = check_leave_application(application)

    assert days == Decimal('4')
    assert any('maximum of 3.00 days at a time' in issue for issue in issues)
    assert any('Insufficient Synthetic earned leave balance' in issue for issue in issues)


@pytest.mark.django_db
def test_sanction_override_requires_reason_and_records_debit(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(leave_context, balance_tracked=True)
    create_ledger_entry(
        leave_context,
        employee,
        leave_type,
        '2',
        LeaveLedger.EntryType.OPENING_BALANCE,
    )
    application = create_application(
        employee,
        leave_type,
        date(2025, 4, 1),
        date(2025, 4, 5),
    )
    group = Group.objects.create(name='Synthetic Leave Officers')
    leave_context['actor'].groups.add(group)
    LeaveWorkflowRole.objects.create(
        role=LeaveWorkflowRole.Role.RECOMMENDER,
        group=group,
    )
    LeaveWorkflowRole.objects.create(
        role=LeaveWorkflowRole.Role.SANCTIONER,
        group=group,
    )

    transition_leave_application(
        application,
        LeaveApplication.Status.RECOMMENDED,
        leave_context['actor'],
    )
    with pytest.raises(ValidationError, match='Insufficient'):
        transition_leave_application(
            application,
            LeaveApplication.Status.SANCTIONED,
            leave_context['actor'],
        )
    sanctioned = transition_leave_application(
        application,
        LeaveApplication.Status.SANCTIONED,
        leave_context['actor'],
        override_reason='Synthetic authorised exception',
    )

    assert sanctioned.status == LeaveApplication.Status.SANCTIONED
    assert sanctioned.override_reason == 'Synthetic authorised exception'
    assert get_leave_balance(employee, leave_type.code) == Decimal('-3')
    assert AuditLog.objects.filter(
        action='leave.application.sanctioned',
    ).exists()

    cancelled = transition_leave_application(
        sanctioned,
        LeaveApplication.Status.CANCELLED,
        leave_context['actor'],
        override_reason='Synthetic cancellation reason',
    )
    assert cancelled.status == LeaveApplication.Status.CANCELLED
    assert get_leave_balance(employee, leave_type.code) == Decimal('2')


@pytest.mark.django_db
def test_overlapping_leave_needs_a_confirmed_combination(leave_context):
    employee = create_employee(leave_context)
    first_type = create_leave_type(leave_context, 'casual')
    second_type = create_leave_type(leave_context, 'duty')
    first = create_application(
        employee,
        first_type,
        date(2025, 5, 5),
        date(2025, 5, 7),
    )
    second = create_application(
        employee,
        second_type,
        date(2025, 5, 6),
        date(2025, 5, 8),
    )

    issues, _days = check_leave_application(second)
    assert any('overlaps another' in issue for issue in issues)

    combination = LeaveCombination(
        leave_type=first_type,
        related_leave_type=second_type,
        may_be_taken_together=True,
        may_be_in_continuation=False,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic combination order',
        status=RuleStatus.CONFIRMED,
    )
    combination.full_clean()
    combination.save()

    issues, _days = check_leave_application(second)
    assert not any('overlaps another' in issue for issue in issues)
    assert first.pk != second.pk


@pytest.mark.django_db
def test_holiday_count_and_half_day_are_configurable(leave_context):
    leave_type = create_leave_type(leave_context, 'casual')
    leave_type.holidays_between_count = False
    leave_type.save()
    holiday = LeaveHoliday.objects.create(
        date=date(2025, 6, 2),
        name='Synthetic test holiday',
    )

    assert count_leave_days(
        date(2025, 6, 1),
        date(2025, 6, 3),
        False,
    ) == Decimal('2')
    assert count_leave_days(
        holiday.date,
        holiday.date,
        False,
        LeaveApplication.DayPart.FIRST_HALF,
    ) == Decimal('0')
    assert count_leave_days(
        date(2025, 6, 4),
        date(2025, 6, 4),
        False,
        LeaveApplication.DayPart.SECOND_HALF,
    ) == Decimal('0.5')


@pytest.mark.django_db
def test_salary_uses_holiday_dates_saved_at_sanction(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(
        leave_context,
        'no-pay-test',
        holidays_between_count=False,
        pay_effect=LeaveType.PayEffect.NO_PAY,
    )
    LeaveHoliday.objects.create(
        date=date(2025, 6, 2),
        name='Synthetic test holiday',
    )
    application = create_application(
        employee,
        leave_type,
        date(2025, 6, 1),
        date(2025, 6, 3),
    )

    transition_leave_application(
        application,
        LeaveApplication.Status.RECOMMENDED,
        leave_context['actor'],
    )
    sanctioned = transition_leave_application(
        application,
        LeaveApplication.Status.SANCTIONED,
        leave_context['actor'],
    )
    LeaveHoliday.objects.filter(date=date(2025, 6, 2)).delete()

    adjustments = salary_leave_adjustments(
        employee,
        date(2025, 6, 1),
        date(2025, 6, 30),
    )

    assert sanctioned.approved_days == Decimal('2')
    assert sanctioned.rule_snapshot['excluded_holiday_dates'] == ['2025-06-02']
    assert adjustments['no_pay_days'] == Decimal('2')


@pytest.mark.django_db
def test_year_end_credit_and_lapse_create_dated_ledger_rows(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(
        leave_context,
        'earned',
        balance_tracked=True,
        credit_rule=LeaveType.CreditRule.FIXED_CALENDAR_YEAR,
        credit_amount=Decimal('2'),
        credit_dates=['01-01'],
        carry_forward_rule=LeaveType.CarryForward.LAPSE,
    )

    process_leave_period(
        date(2025, 1, 1),
        date(2025, 6, 30),
        LeaveCreditRun.Kind.HALF_YEAR,
        leave_context['actor'],
    )
    run = process_leave_period(
        date(2025, 1, 1),
        date(2025, 12, 31),
        LeaveCreditRun.Kind.YEAR_END,
        leave_context['actor'],
    )

    assert run.result == {'credited_rows': 0, 'lapsed_rows': 1, 'issues': []}
    assert get_leave_balance(employee, leave_type.code, date(2025, 1, 2)) == 2
    assert get_leave_balance(employee, leave_type.code, date(2025, 12, 31)) == 0
    assert list(
        LeaveLedger.objects.filter(employee=employee).values_list(
            'effective_date',
            'entry_type',
            'amount',
        )
    ) == [
        (date(2025, 1, 1), LeaveLedger.EntryType.ANNUAL_CREDIT, Decimal('2.00')),
        (date(2025, 12, 31), LeaveLedger.EntryType.LAPSE, Decimal('-2.00')),
    ]
    with pytest.raises(ValidationError, match='already been processed'):
        process_leave_period(
            date(2025, 1, 1),
            date(2025, 12, 31),
            LeaveCreditRun.Kind.YEAR_END,
            leave_context['actor'],
        )


@pytest.mark.django_db
def test_credit_processing_uses_each_employees_configured_rule_set(leave_context):
    teaching_employee = create_employee(leave_context, 'TEST-TEACHING-001')
    ministerial_employee = create_employee(
        leave_context,
        'TEST-MINISTERIAL-001',
        category='ministerial',
    )
    ministerial_rules = LeaveRuleSet(
        name='Synthetic Ministerial leave rules',
        layer=LeaveRuleSet.Layer.KERALA,
        priority_order=11,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic Ministerial order',
        status=RuleStatus.CONFIRMED,
    )
    ministerial_rules.full_clean()
    ministerial_rules.save()
    mapping = CategoryRuleSet(
        category=leave_context['options']['ministerial'],
        rule_set=ministerial_rules,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic Ministerial category mapping',
        status=RuleStatus.CONFIRMED,
    )
    mapping.full_clean()
    mapping.save()
    leave_type = create_leave_type(
        leave_context,
        'earned',
        balance_tracked=True,
        credit_rule=LeaveType.CreditRule.FIXED_CALENDAR_YEAR,
        credit_amount=Decimal('1'),
        credit_dates=['01-01'],
    )

    run = process_leave_period(
        date(2025, 1, 1),
        date(2025, 12, 31),
        LeaveCreditRun.Kind.YEAR_END,
        leave_context['actor'],
    )

    assert run.result['credited_rows'] == 1
    assert get_leave_balance(teaching_employee, leave_type.code) == Decimal('1')
    assert get_leave_balance(ministerial_employee, leave_type.code) == Decimal('0')


@pytest.mark.django_db
def test_leap_day_service_anniversary_requires_an_approved_date(leave_context):
    employee = create_employee(leave_context)
    Employee.objects.filter(pk=employee.pk).update(
        date_of_joining=date(2020, 2, 29),
    )
    create_leave_type(
        leave_context,
        'earned',
        balance_tracked=True,
        credit_rule=LeaveType.CreditRule.COMPLETED_SERVICE_YEAR,
        credit_amount=Decimal('1'),
    )

    with pytest.raises(ValidationError, match='Confirm the anniversary date'):
        process_leave_period(
            date(2021, 1, 1),
            date(2021, 12, 31),
            LeaveCreditRun.Kind.YEAR_END,
            leave_context['actor'],
        )
    assert not LeaveCreditRun.objects.exists()


@pytest.mark.django_db
def test_duty_credit_requires_attendance_and_uses_configured_interval(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(
        leave_context,
        'earned',
        balance_tracked=True,
        credit_rule=LeaveType.CreditRule.DUTY_DAYS,
        credit_amount=Decimal('1.5'),
        duty_days_required=10,
    )

    with pytest.raises(ValidationError, match='no duty-day record'):
        process_leave_period(
            date(2025, 1, 1),
            date(2025, 6, 30),
            LeaveCreditRun.Kind.HALF_YEAR,
            leave_context['actor'],
        )
    assert not LeaveCreditRun.objects.exists()

    LeaveDutyDays.objects.create(
        employee=employee,
        period_start=date(2025, 1, 1),
        period_end=date(2025, 6, 30),
        duty_days=20,
        order_reference='Synthetic attendance source',
        recorded_by=leave_context['actor'],
    )
    process_leave_period(
        date(2025, 1, 1),
        date(2025, 6, 30),
        LeaveCreditRun.Kind.HALF_YEAR,
        leave_context['actor'],
    )

    assert get_leave_balance(employee, leave_type.code) == Decimal('3')


@pytest.mark.django_db
def test_leave_rules_import_validates_previews_and_audits(leave_context):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Leave Rules'
    sheet.append(LEAVE_RULE_HEADERS)
    values = {
        'Code': 'synthetic-import',
        'Name': 'Synthetic imported leave',
        'Effective From': date(2025, 1, 1),
        'Effective To': None,
        'Order Reference': 'Synthetic import order',
        'Applicable Categories': 'teaching',
        'Applicable Sexes': 'All',
        'Unit': LeaveType.Unit.WHOLE,
        'Holidays Between Count': True,
        'Balance Tracked': False,
        'Credit Rule': LeaveType.CreditRule.NONE,
        'Credit Amount': None,
        'Credit Dates': None,
        'Duty Days Required': None,
        'Maximum Balance': None,
        'Maximum at a Time': None,
        'Maximum Whole Service': None,
        'Carry Forward Rule': LeaveType.CarryForward.CARRY,
        'Maximum Carry Forward': None,
        'Pay Effect': LeaveType.PayEffect.FULL_PAY,
        'Half Pay Basis': None,
        'Qualifying for Increment': True,
        'Qualifying for Career Advancement': True,
        'Qualifying for Probation': True,
        'Debit Account Code': None,
        'Debit Ratio': None,
        'Certificate Required': False,
        'Minimum Days per Application': 1,
        'Maximum Days per Application': 10,
        'Encashable': False,
        'Encashment Limit': None,
    }
    sheet.append([values[header] for header in LEAVE_RULE_HEADERS])
    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)

    rows, errors = validate_leave_workbook(stream, leave_context['base_rule_set'])
    assert errors == []
    assert rows[0]['code'] == 'synthetic-import'
    imported = save_leave_rules(
        leave_context['base_rule_set'],
        rows,
        leave_context['actor'],
        'synthetic-leave-rules.xlsx',
    )

    assert len(imported) == 1
    assert imported[0].status == RuleStatus.CONFIRMED
    assert imported[0].applicable_categories.get().code == 'teaching'
    assert AuditLog.objects.filter(action='leavetype.imported').exists()


@pytest.mark.django_db
def test_leave_reports_export_register_balances_and_month_summary(leave_context):
    employee = create_employee(leave_context)
    leave_type = create_leave_type(
        leave_context,
        'earned',
        balance_tracked=True,
    )
    create_ledger_entry(
        leave_context,
        employee,
        leave_type,
        '6',
        LeaveLedger.EntryType.OPENING_BALANCE,
    )

    register = load_workbook(
        BytesIO(leave_register_excel().content),
        read_only=True,
    ).active
    balance = load_workbook(
        BytesIO(employee_leave_balance_excel(employee, date(2025, 1, 1)).content),
        read_only=True,
    ).active
    application = create_application(
        employee,
        leave_type,
        date(2025, 7, 1),
        date(2025, 7, 2),
    )
    application.status = LeaveApplication.Status.SANCTIONED
    application.rule_snapshot = {
        'pay_effect': LeaveType.PayEffect.FULL_PAY,
        'holidays_between_count': True,
    }
    LeaveApplication.objects.filter(pk=application.pk).update(
        status=LeaveApplication.Status.SANCTIONED,
        rule_snapshot=application.rule_snapshot,
        requested_days=Decimal('2'),
        approved_days=Decimal('2'),
    )
    summary = load_workbook(
        BytesIO(month_wise_leave_summary_excel(
            date(2025, 7, 1),
            date(2025, 7, 31),
        ).content),
        read_only=True,
    ).active

    assert register['A1'].value == 'Effective Date'
    assert balance['A1'].value == 'Employee Code'
    earned_row = next(
        row
        for row in balance.iter_rows(min_row=2, values_only=True)
        if row[2] == 'earned'
    )
    assert earned_row[6] == 6
    assert summary['A1'].value == 'Month'
    assert summary['F2'].value == 2


@pytest.mark.django_db
def test_salary_receives_sanctioned_no_pay_and_half_pay_leave(leave_context):
    employee = create_employee(leave_context, 'TEST-LEAVE-PAY')
    version = PayScaleVersion.objects.create(
        name='Synthetic leave payroll scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic pay scale order',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='TEST',
        name='Synthetic leave pay level',
    )
    pay_designation = PayDesignation.objects.create(
        name='Synthetic leave pay designation',
        category='teaching',
        pay_level=level,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic pay designation order',
    )
    cell = PayMatrix.objects.create(
        level=level,
        cell_number=1,
        basic_pay=10000,
        verification_status=PayMatrix.VerificationStatus.VERIFIED,
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=pay_designation,
        pay_level=level,
        pay_matrix=cell,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic employee pay assignment',
    )
    assignment.full_clean()
    assignment.save()
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('10'),
        effective_from=date(2025, 3, 1),
        payable_from=date(2025, 3, 1),
        order_reference='Synthetic DA order',
    )
    SalaryConfiguration.objects.get_or_create(
        pk=1,
        defaults={
            'institution_name': 'Synthetic Test Institution',
            'da_rounding_rule': SalaryConfiguration.RoundingRule.HALF_UP,
        },
    )
    SalaryConfiguration.objects.filter(pk=1).update(
        da_rounding_rule=SalaryConfiguration.RoundingRule.HALF_UP,
    )
    SalaryMonth.objects.create(month=date(2025, 3, 1))

    no_pay_type = create_leave_type(
        leave_context,
        'no-pay-test',
        pay_effect=LeaveType.PayEffect.NO_PAY,
    )
    half_pay_type = create_leave_type(
        leave_context,
        'half-pay-test',
        pay_effect=LeaveType.PayEffect.HALF_PAY,
        half_pay_basis=LeaveType.HalfPayBasis.BASIC,
    )
    for leave_type, day in ((no_pay_type, 5), (half_pay_type, 7)):
        application = create_application(
            employee,
            leave_type,
            date(2025, 3, day),
            date(2025, 3, day),
        )
        transition_leave_application(
            application,
            LeaveApplication.Status.RECOMMENDED,
            leave_context['actor'],
        )
        transition_leave_application(
            application,
            LeaveApplication.Status.SANCTIONED,
            leave_context['actor'],
        )
    Module.objects.filter(app_label='salary').update(enabled=True)
    Module.objects.filter(app_label='leave').update(enabled=True)

    result = process_salary_month(
        SalaryMonth.objects.get(month=date(2025, 3, 1)),
        leave_context['actor'],
    )
    no_pay_line = SalaryLine.objects.get(
        salary_month=result['salary_month'],
        employee=employee,
        head_name='Loss of Pay',
    )
    half_pay_line = SalaryLine.objects.get(
        salary_month=result['salary_month'],
        employee=employee,
        head_name='Half Pay Leave - Basic pay',
    )

    assert no_pay_line.amount == 355
    assert no_pay_line.calculation_snapshot['approved_no_pay_days'] == '1'
    assert half_pay_line.amount == 161
    assert half_pay_line.calculation_snapshot['pay_reduction_factor'] == '0.5'
    assert get_month_totals(result['salary_month'], employee.pk) == {
        'gross': 12200,
        'total_deductions': 516,
        'net': 11684,
    }
