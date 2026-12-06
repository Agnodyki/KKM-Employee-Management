from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client
from openpyxl import Workbook

from core.models import Module
from core.services import set_module_enabled
from dutyallowance.imports import validate_duty_type_workbook
from dutyallowance.models import DutyAssignment, DutyType, DutyTypeSlab
from employee.models import (
    Department,
    Designation as EmployeeDesignation,
    Employee,
    EmployeeOption,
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
from salary.models import SalaryConfiguration, SalaryLine, SalaryMonth
from salary.services import process_salary_month


@pytest.fixture
def duty_context(db):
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
    department = Department.objects.create(name='Synthetic Duty Department')
    employee_designation = EmployeeDesignation.objects.create(
        name='Synthetic Duty Lecturer',
    )
    version = PayScaleVersion.objects.create(
        name='Synthetic duty test scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic duty scale order',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='DUTY-TEST',
        name='Synthetic duty level',
    )
    pay_designation = PayDesignation.objects.create(
        name='Synthetic duty pay designation',
        category='teaching',
        pay_level=level,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic duty designation order',
    )
    cell = PayMatrix.objects.create(
        level=level,
        cell_number=1,
        basic_pay=10000,
        verification_status=PayMatrix.VerificationStatus.VERIFIED,
    )
    configuration, _created = SalaryConfiguration.objects.get_or_create(
        pk=1,
        defaults={
            'institution_name': 'Synthetic Duty Institution',
            'da_rounding_rule': SalaryConfiguration.RoundingRule.HALF_UP,
        },
    )
    configuration.da_rounding_rule = SalaryConfiguration.RoundingRule.HALF_UP
    configuration.save()
    actor = get_user_model().objects.create_user(username='synthetic-duty-user')
    Module.objects.filter(app_label='salary').update(enabled=True)
    Module.objects.filter(app_label='dutyallowance').update(enabled=True)
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('10.0000'),
        effective_from=date(2025, 3, 1),
        payable_from=date(2025, 3, 1),
        order_reference='Synthetic duty DA order',
    )
    return {
        'options': options,
        'department': department,
        'employee_designation': employee_designation,
        'pay_designation': pay_designation,
        'level': level,
        'cell': cell,
        'actor': actor,
    }


def create_duty_employee(context, code='DUTY-EMP-001'):
    employee = Employee.objects.create(
        employee_code=code,
        salutation=context['options']['mr'],
        name=f'Synthetic Employee {code}',
        date_of_birth=date(1990, 1, 1),
        sex=context['options']['other'],
        date_of_joining=date(2020, 1, 1),
        category=context['options']['teaching'],
        designation=context['employee_designation'],
        department=context['department'],
        status=context['options']['active'],
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=context['pay_designation'],
        pay_level=context['level'],
        pay_matrix=context['cell'],
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic employee pay order',
    )
    assignment.full_clean()
    assignment.save()
    return employee


def create_duty_type(*, taxable=True, rate=Decimal('3100')):
    duty_type = DutyType(
        name='Synthetic acting principal',
        calculation_type=DutyType.CalculationType.FIXED,
        rate=rate,
        taxable=taxable,
        effective_from=date(2025, 1, 1),
        order_reference='Synthetic allowance order',
        rate_status=DutyType.RateStatus.CONFIRMED,
    )
    duty_type.full_clean()
    duty_type.save()
    return duty_type


def create_salary_month():
    return SalaryMonth.objects.create(month=date(2025, 3, 1))


def process_employee(context, employee, duty_type, from_date, to_date=None):
    DutyAssignment.objects.create(
        employee=employee,
        duty_type=duty_type,
        from_date=from_date,
        to_date=to_date,
        order_reference='Synthetic duty assignment order',
    )
    month = create_salary_month()
    result = process_salary_month(month, context['actor'])
    return result, month


@pytest.mark.django_db
def test_full_month_duty_assignment_creates_full_credit(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = create_duty_type()

    result, month = process_employee(
        duty_context,
        employee,
        duty_type,
        date(2025, 3, 1),
    )

    line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        calculation_snapshot__duty_type_id=duty_type.pk,
    )
    assert result['processed_employee_count'] == 1
    assert line.amount == 3100


@pytest.mark.django_db
def test_assignment_starting_midmonth_is_prorated_by_calendar_days(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = create_duty_type()

    _result, month = process_employee(
        duty_context,
        employee,
        duty_type,
        date(2025, 3, 16),
    )

    line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name__startswith='Duty ',
    )
    assert line.amount == 1600
    assert line.calculation_snapshot['active_days'] == 16


@pytest.mark.django_db
def test_assignment_ending_midmonth_is_prorated_by_calendar_days(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = create_duty_type()

    _result, month = process_employee(
        duty_context,
        employee,
        duty_type,
        date(2025, 3, 1),
        date(2025, 3, 15),
    )

    line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name__startswith='Duty ',
    )
    assert line.amount == 1500
    assert line.calculation_snapshot['active_days'] == 15


@pytest.mark.django_db
def test_overlapping_assignment_for_same_employee_and_duty_is_rejected(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = create_duty_type()
    DutyAssignment.objects.create(
        employee=employee,
        duty_type=duty_type,
        from_date=date(2025, 3, 1),
        to_date=date(2025, 3, 20),
        order_reference='Synthetic first assignment',
    )
    overlapping = DutyAssignment(
        employee=employee,
        duty_type=duty_type,
        from_date=date(2025, 3, 20),
        order_reference='Synthetic overlapping assignment',
    )

    with pytest.raises(ValidationError, match='overlapping'):
        overlapping.full_clean()


@pytest.mark.django_db
def test_unconfirmed_amount_blocks_employee_instead_of_using_zero(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = DutyType.objects.create(
        name='Synthetic unconfirmed allowance',
        calculation_type=DutyType.CalculationType.FIXED,
        effective_from=date(2025, 1, 1),
        taxable=True,
        rate_status=DutyType.RateStatus.TO_CONFIRM,
    )

    result, month = process_employee(
        duty_context,
        employee,
        duty_type,
        date(2025, 3, 1),
    )

    assert result['processed_employee_count'] == 0
    assert 'not fully configured' in result['issues'][0]['reason']
    assert not SalaryLine.objects.filter(salary_month=month, employee=employee).exists()


@pytest.mark.django_db
def test_taxable_status_is_copied_to_salary_line(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = create_duty_type(taxable=False)

    _result, month = process_employee(
        duty_context,
        employee,
        duty_type,
        date(2025, 3, 1),
    )

    line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name__startswith='Duty ',
    )
    assert line.taxable is False


@pytest.mark.django_db
def test_basic_pay_slab_sets_duty_allowance_amount(duty_context):
    employee = create_duty_employee(duty_context)
    duty_type = DutyType(
        name='Synthetic slab duty',
        calculation_type=DutyType.CalculationType.SLAB,
        taxable=True,
        effective_from=date(2025, 1, 1),
        order_reference='Synthetic slab order',
        rate_status=DutyType.RateStatus.CONFIRMED,
    )
    duty_type.full_clean()
    duty_type.save()
    slab = DutyTypeSlab(
        duty_type=duty_type,
        minimum_basic=0,
        maximum_basic=10000,
        amount=2200,
    )
    slab.full_clean()
    slab.save()
    _result, month = process_employee(
        duty_context,
        employee,
        duty_type,
        date(2025, 3, 1),
    )

    line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name__startswith='Duty ',
    )
    assert line.amount == 2200
    assert line.rate_label == 'Basic-pay slab, prorated by calendar days'


@pytest.mark.django_db
def test_excel_import_validation_preserves_unconfirmed_blank_rates(duty_context):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Duty Types'
    sheet.append((
        'Name',
        'Calculation Type',
        'Amount or Percentage',
        'Taxable',
        'Effective From',
        'Order Reference',
        'Active',
    ))
    sheet.append((
        'Synthetic imported duty',
        'Fixed amount',
        None,
        None,
        None,
        None,
        'Yes',
    ))
    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)

    rows, errors = validate_duty_type_workbook(stream)

    assert errors == []
    assert rows[0]['rate'] == ''
    assert rows[0]['rate_status'] == DutyType.RateStatus.TO_CONFIRM


@pytest.mark.django_db
def test_module_can_be_switched_off_and_blocks_its_admin_urls(duty_context):
    module = Module.objects.get(app_label='dutyallowance')

    set_module_enabled(module, False, duty_context['actor'])
    salary_module = Module.objects.get(app_label='salary')
    salary_module.enabled = False
    salary_module.save(update_fields=('enabled',))
    with pytest.raises(ValidationError, match='salary'):
        set_module_enabled(module, True, duty_context['actor'])

    response = Client().get('/admin/dutyallowance/dutytype/')

    assert response.status_code == 503
    module.refresh_from_db()
    assert module.enabled is False
    salary_module.enabled = True
    salary_module.save(update_fields=('enabled',))
    set_module_enabled(module, True, duty_context['actor'])
    module.refresh_from_db()
    assert module.enabled is True
