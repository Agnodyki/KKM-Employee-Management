from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from openpyxl import Workbook

from core.models import Module
from employee.models import (
    Department,
    Designation as EmployeeDesignation,
    Employee,
    EmployeeOption,
)
from increment.models import (
    AdvanceIncrementRule,
    CASRecord,
    CASStageRule,
    IncrementHistory,
    IncrementRule,
    QualificationCategory,
    RuleStatus,
)
from increment.services import (
    apply_advance_increment,
    calculate_next_increment,
    get_employee_next_increment,
    calculate_cas_eligibility,
    record_cas_promotion,
)
from increment.imports import (
    CAS_HEADERS,
    INCREMENT_HEADERS,
    validate_cas_workbook,
    validate_increment_workbook,
)
from leave.models import LeaveApplication, LeaveRuleSet, LeaveType
from payscale.models import (
    DARate,
    Designation as PayDesignation,
    EmployeePayAssignment,
    PayLevel,
    PayMatrix,
    PayScaleVersion,
    PayScheme,
)
from salary.models import SalaryConfiguration, SalaryMonth
from salary.services import process_salary_month


@pytest.fixture
def increment_context(db):
    options = {}
    for kind, code, label in (
        ('salutation', 'mr', 'Mr.'),
        ('sex', 'other', 'Other'),
        ('category', 'teaching', 'Teaching'),
        ('status', 'active', 'Active'),
    ):
        options[code], _created = EmployeeOption.objects.get_or_create(
            kind=kind,
            code=code,
            defaults={'label': label},
        )
    department = Department.objects.create(name='Synthetic Increment Department')
    employee_designation = EmployeeDesignation.objects.create(
        name='Synthetic Increment Lecturer',
    )
    version = PayScaleVersion.objects.create(
        name='Synthetic increment scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2000, 1, 1),
        order_reference='Synthetic increment scale order',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='SYN',
        name='Synthetic increment level',
    )
    pay_designation = PayDesignation.objects.create(
        name='Synthetic increment pay designation',
        category='teaching',
        pay_level=level,
        effective_from=date(2000, 1, 1),
        order_reference='Synthetic designation order',
    )
    cells = [
        PayMatrix.objects.create(
            level=level,
            cell_number=number,
            basic_pay=10000 + (number - 1) * 500,
            verification_status=PayMatrix.VerificationStatus.VERIFIED,
        )
        for number in (1, 2, 3)
    ]
    actor = get_user_model().objects.create_user(username='synthetic-increment-user')
    rule = IncrementRule.objects.get(scheme=PayScheme.UGC_TEACHING)
    rule.increment_dates = ['01-01', '07-01']
    rule.minimum_qualifying_service_months = 6
    rule.probation_months = 12
    rule.first_increment_on_probation_completion = False
    rule.effective_from = date(2000, 1, 1)
    rule.order_reference = 'Synthetic increment order'
    rule.status = RuleStatus.CONFIRMED
    rule.full_clean()
    rule.save()
    Module.objects.filter(app_label='increment').update(enabled=True)

    return {
        'options': options,
        'department': department,
        'employee_designation': employee_designation,
        'version': version,
        'level': level,
        'pay_designation': pay_designation,
        'cells': cells,
        'actor': actor,
        'rule': rule,
    }


def create_employee(context, code, joining_date, *, confirmation_date=None):
    employee = Employee.objects.create(
        employee_code=code,
        salutation=context['options']['mr'],
        name=f'Synthetic Employee {code}',
        date_of_birth=date(1990, 1, 1),
        sex=context['options']['other'],
        date_of_joining=joining_date,
        date_of_confirmation=confirmation_date,
        category=context['options']['teaching'],
        designation=context['employee_designation'],
        department=context['department'],
        status=context['options']['active'],
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=context['pay_designation'],
        pay_level=context['level'],
        pay_matrix=context['cells'][0],
        effective_from=joining_date,
        order_reference='Synthetic employee pay order',
    )
    assignment.full_clean()
    assignment.save()
    return employee


@pytest.mark.django_db
def test_scheduled_dates_respect_joining_dates_around_january_and_july(
    increment_context,
):
    context = increment_context
    july_employee = create_employee(
        context,
        'SYN-INC-JUL',
        date(2024, 12, 31),
    )
    january_employee = create_employee(
        context,
        'SYN-INC-JAN',
        date(2025, 1, 2),
    )

    july_result = calculate_next_increment(
        july_employee.date_of_joining,
        None,
        None,
        PayScheme.UGC_TEACHING,
        assignment=july_employee.payscale_assignments.first(),
        as_of=date(2024, 12, 30),
    )
    january_result = calculate_next_increment(
        january_employee.date_of_joining,
        None,
        None,
        PayScheme.UGC_TEACHING,
        assignment=january_employee.payscale_assignments.first(),
        as_of=date(2025, 1, 1),
    )

    assert july_result.next_increment_date == date(2025, 7, 1)
    assert january_result.next_increment_date == date(2026, 1, 1)


@pytest.mark.django_db
def test_missing_next_matrix_cell_is_reported_without_guessing(increment_context):
    context = increment_context
    employee = create_employee(context, 'SYN-INC-MISSING', date(2024, 1, 1))
    PayMatrix.objects.filter(pk=context['cells'][1].pk).delete()

    result = calculate_next_increment(
        employee.date_of_joining,
        None,
        None,
        PayScheme.UGC_TEACHING,
        assignment=employee.payscale_assignments.first(),
        as_of=date(2024, 1, 2),
    )

    assert result.next_increment_date == date(2024, 7, 1)
    assert result.new_basic_pay is None
    assert 'No next pay matrix cell exists' in result.message


@pytest.mark.django_db
def test_non_qualifying_approved_leave_moves_increment_date(increment_context):
    context = increment_context
    employee = create_employee(context, 'SYN-INC-LEAVE', date(2024, 1, 1))
    Module.objects.filter(app_label='leave').update(enabled=True)
    leave_rule_set = LeaveRuleSet.objects.create(
        name='Synthetic leave rules',
        layer=LeaveRuleSet.Layer.KERALA,
        priority_order=1,
        effective_from=date(2000, 1, 1),
        order_reference='Synthetic leave order',
        status='confirmed',
    )
    leave_type = LeaveType.objects.create(
        rule_set=leave_rule_set,
        code='synthetic-non-qualifying',
        name='Synthetic non-qualifying leave',
        holidays_between_count=True,
        qualifying_for_increment=False,
        qualifying_for_career_advancement=True,
        status='confirmed',
        effective_from=date(2000, 1, 1),
        order_reference='Synthetic leave type order',
    )
    application = LeaveApplication.objects.create(
        employee=employee,
        leave_type=leave_type,
        from_date=date(2024, 6, 10),
        to_date=date(2024, 6, 10),
        reason='Synthetic approved leave',
    )
    LeaveApplication.objects.filter(pk=application.pk).update(
        status=LeaveApplication.Status.SANCTIONED,
        approved_days=Decimal('1'),
        approved_to_date=date(2024, 6, 10),
    )

    result = get_employee_next_increment(employee, as_of=date(2024, 1, 2))

    assert result.next_increment_date == date(2024, 7, 2)


@pytest.mark.django_db
def test_advance_increment_is_off_by_default(increment_context):
    context = increment_context
    employee = create_employee(context, 'SYN-INC-ADVANCE', date(2024, 1, 1))
    rule = AdvanceIncrementRule(
        scheme=PayScheme.UGC_TEACHING,
        qualification_category=QualificationCategory.PHD,
    )

    assert rule.enabled is False
    with pytest.raises(ValidationError, match='OFF or not configured'):
        apply_advance_increment(
            employee,
            QualificationCategory.PHD,
            date(2024, 7, 1),
            context['actor'],
        )
    assert not IncrementHistory.objects.filter(employee=employee).exists()


@pytest.mark.django_db
def test_salary_run_warns_and_applies_only_confirmed_increment(increment_context):
    context = increment_context
    employee = create_employee(context, 'SYN-INC-SALARY', date(2024, 1, 1))
    context['rule'].minimum_qualifying_service_months = 0
    context['rule'].save()
    configuration = SalaryConfiguration.objects.get(pk=1)
    configuration.institution_name = 'Synthetic Increment Test Institution'
    configuration.save()
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('0'),
        effective_from=date(2025, 1, 1),
        payable_from=date(2025, 1, 1),
        order_reference='Synthetic salary DA order',
    )
    month = SalaryMonth.objects.create(month=date(2025, 1, 1))

    first_run = process_salary_month(month, context['actor'])
    assert first_run['increment_warnings'][0]['applied'] is False
    assert 'not given' in first_run['increment_warnings'][0]['message']
    assert employee.payscale_assignments.count() == 1

    second_run = process_salary_month(
        month,
        context['actor'],
        [employee.pk],
    )
    assert second_run['increment_warnings'][0]['applied'] is True
    assert employee.payscale_assignments.count() == 2
    history = IncrementHistory.objects.get(employee=employee)
    assert history.date == date(2025, 1, 1)
    assert history.old_basic == 10000
    assert history.new_basic == 10500


@pytest.mark.django_db
def test_cas_tracker_flags_eligibility_and_promotion_creates_assignment(
    increment_context,
):
    context = increment_context
    employee = create_employee(context, 'SYN-INC-CAS', date(2020, 1, 1))
    next_level = PayLevel.objects.create(
        scale_version=context['version'],
        level_code='SYN-NEXT',
        name='Synthetic next CAS level',
    )
    next_cell = PayMatrix.objects.create(
        level=next_level,
        cell_number=1,
        basic_pay=20000,
        verification_status=PayMatrix.VerificationStatus.VERIFIED,
    )
    next_designation = PayDesignation.objects.create(
        name='Synthetic next CAS designation',
        category='teaching',
        pay_level=next_level,
        effective_from=date(2000, 1, 1),
        order_reference='Synthetic next designation order',
    )
    rule = CASStageRule(
        from_level=context['level'],
        to_level=next_level,
        qualification_category=QualificationCategory.PHD,
        minimum_service_years=3,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic CAS order',
        status=RuleStatus.CONFIRMED,
    )
    rule.full_clean()
    rule.save()
    record = CASRecord(
        employee=employee,
        current_level=context['level'],
        entered_current_level_date=date(2020, 1, 1),
        qualification_category=QualificationCategory.PHD,
    )
    record.full_clean()
    record.save()

    eligibility = calculate_cas_eligibility(record, as_of=date(2024, 1, 1))
    assert eligibility.earliest_eligibility_date == date(2023, 1, 1)

    promoted = record_cas_promotion(
        employee,
        designation=next_designation,
        pay_level=next_level,
        pay_matrix=next_cell,
        effective_date=date(2024, 2, 1),
        qualification_category=QualificationCategory.PHD,
        order_reference='Synthetic promotion order',
        actor=context['actor'],
    )
    assert promoted.current_level == next_level
    assert employee.payscale_assignments.count() == 2
    assert IncrementHistory.objects.get(
        employee=employee,
        kind=IncrementHistory.Kind.PROMOTION,
    ).new_basic == 20000


@pytest.mark.django_db
def test_excel_rule_imports_validate_empty_placeholders(increment_context):
    context = increment_context
    increment_book = Workbook()
    increment_sheet = increment_book.active
    increment_sheet.title = 'Increment Rules'
    increment_sheet.append(INCREMENT_HEADERS)
    increment_sheet.append(['Kerala State', None, None, None, None, None, None, None, None])
    increment_upload = BytesIO()
    increment_book.save(increment_upload)
    increment_upload.seek(0)

    increment_rows, increment_errors = validate_increment_workbook(increment_upload)
    assert increment_errors == []
    assert increment_rows[0]['status'] == RuleStatus.TO_CONFIRM
    assert increment_rows[0]['increment_dates'] == []
    assert increment_rows[0]['minimum_qualifying_service_months'] is None

    next_level = PayLevel.objects.create(
        scale_version=context['version'],
        level_code='SYN-IMPORT',
        name='Synthetic CAS import level',
    )
    cas_book = Workbook()
    cas_sheet = cas_book.active
    cas_sheet.title = 'CAS Rules'
    cas_sheet.append(CAS_HEADERS)
    cas_sheet.append([
        context['level'].level_code,
        next_level.level_code,
        'PhD',
        None,
        None,
        None,
        None,
        None,
    ])
    cas_upload = BytesIO()
    cas_book.save(cas_upload)
    cas_upload.seek(0)

    cas_rows, cas_errors = validate_cas_workbook(
        cas_upload,
        context['version'],
    )
    assert cas_errors == []
    assert cas_rows[0]['status'] == RuleStatus.TO_CONFIRM
    assert cas_rows[0]['minimum_service_years'] is None


@pytest.mark.django_db
def test_increment_module_requires_core_employee_and_payscale(increment_context):
    module = Module.objects.get(app_label='increment')
    state_placeholder = IncrementRule.objects.get(
        scheme=PayScheme.KERALA_STATE,
    )

    assert module.enabled is True
    assert module.depends_on == ['core', 'employee', 'payscale']
    assert state_placeholder.increment_dates == []
    assert state_placeholder.minimum_qualifying_service_months is None
    assert state_placeholder.probation_months is None
    assert state_placeholder.order_reference == ''
    assert state_placeholder.status == RuleStatus.TO_CONFIRM


@pytest.mark.django_db
def test_disabled_increment_module_blocks_admin_urls(client, increment_context):
    Module.objects.filter(app_label='increment').update(enabled=False)

    response = client.get('/admin/increment/incrementrule/')

    assert response.status_code == 503


@pytest.mark.django_db
def test_increment_admin_calendar_and_import_pages_render(client, increment_context):
    user = get_user_model().objects.create_superuser(
        username='synthetic-increment-admin',
        email='',
        password='sample-password',
    )
    user.account_profile.must_change_password = False
    user.account_profile.save(update_fields=('must_change_password',))
    client.force_login(user)

    calendar_response = client.get(
        '/admin/increment/incrementrule/increment-calendar/?month=2025-01-01'
    )
    import_response = client.get('/admin/increment/incrementrule/import-rules/')

    assert calendar_response.status_code == 200
    assert b'Employees with increments this month' in calendar_response.content
    assert import_response.status_code == 200
    assert b'Import increment rules' in import_response.content
