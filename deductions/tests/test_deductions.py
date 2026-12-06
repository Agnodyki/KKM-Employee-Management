from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory
from openpyxl import load_workbook

from core.models import AuditLog, Module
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
from salary.models import (
    SalaryConfiguration,
    SalaryLine,
    SalaryMonth,
)
from salary.reports import payslips_pdf
from salary.services import get_month_totals, process_salary_month

from deductions.admin import DeductionTypeAdmin
from deductions.models import (
    DeductionType,
    EmployeeDeduction,
    LoanAccount,
    LoanRecovery,
)
from deductions.reports import deduction_schedule_excel, deduction_schedule_pdf


@pytest.fixture
def deduction_context(db):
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

    department = Department.objects.create(name='Synthetic Deduction Department')
    employee_designation = EmployeeDesignation.objects.create(
        name='Synthetic Deduction Lecturer',
    )
    version = PayScaleVersion.objects.create(
        name='Synthetic deduction test scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic test pay order',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='TEST',
        name='Synthetic deduction level',
    )
    pay_designation = PayDesignation.objects.create(
        name='Synthetic deduction pay designation',
        category='teaching',
        pay_level=level,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic test designation order',
    )
    cell = PayMatrix.objects.create(
        level=level,
        cell_number=1,
        basic_pay=10000,
        verification_status=PayMatrix.VerificationStatus.VERIFIED,
    )
    employee = Employee.objects.create(
        employee_code='TEST-DEDUCTION-001',
        salutation=options['mr'],
        name='Synthetic Deduction Employee',
        date_of_birth=date(1990, 1, 1),
        sex=options['other'],
        date_of_joining=date(2020, 1, 1),
        category=options['teaching'],
        designation=employee_designation,
        department=department,
        status=options['active'],
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=pay_designation,
        pay_level=level,
        pay_matrix=cell,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic pay assignment',
    )
    assignment.full_clean()
    assignment.save()
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('10.0000'),
        effective_from=date(2025, 1, 1),
        payable_from=date(2025, 1, 1),
        order_reference='Synthetic test DA order',
    )
    SalaryConfiguration.objects.get_or_create(
        pk=1,
        defaults={
            'institution_name': 'Synthetic Deduction Institution',
            'da_rounding_rule': SalaryConfiguration.RoundingRule.HALF_UP,
        },
    )
    actor = get_user_model().objects.create_user(
        username='synthetic-deduction-payroll',
    )
    Module.objects.filter(
        app_label__in=('core', 'employee', 'payscale', 'salary', 'deductions'),
    ).update(enabled=True)

    return {'employee': employee, 'actor': actor}


def create_deduction_type(
    *,
    code='synthetic-fixed',
    name='Synthetic fixed deduction',
    calculation_type=DeductionType.CalculationType.FIXED,
    rate=Decimal('150.0000'),
    employer_rate=None,
    rate_status=DeductionType.RateStatus.CONFIRMED,
    slab_rates=None,
    slab_basis='',
    order=10,
):
    deduction_type = DeductionType(
        code=code,
        name=name,
        calculation_type=calculation_type,
        slab_basis=slab_basis,
        rate=rate,
        employer_rate=employer_rate,
        applicable_category=DeductionType.Category.ALL,
        order_of_deduction=order,
        effective_from=date(2025, 1, 1),
        order_reference='Synthetic approved test reference',
        rate_status=rate_status,
        slab_rates=slab_rates or [],
    )
    deduction_type.full_clean()
    deduction_type.save()
    return deduction_type


def enrol(employee, deduction_type, *, reference='', **overrides):
    assignment = EmployeeDeduction(
        employee=employee,
        deduction_type=deduction_type,
        start_month=date(2025, 1, 1),
        reference_number=reference,
        **overrides,
    )
    assignment.full_clean()
    assignment.save()
    return assignment


def create_salary_month(month=date(2025, 3, 1)):
    return SalaryMonth.objects.create(month=month)


@pytest.mark.django_db
def test_fixed_and_percentage_deductions_are_added_to_debit_lines(deduction_context):
    employee = deduction_context['employee']
    fixed_type = create_deduction_type()
    percentage_type = create_deduction_type(
        code='synthetic-percentage',
        name='Synthetic percentage deduction',
        calculation_type=DeductionType.CalculationType.PERCENTAGE_BASIC,
        rate=Decimal('5.0000'),
        order=20,
    )
    enrol(employee, fixed_type)
    enrol(employee, percentage_type)
    month = create_salary_month()

    result = process_salary_month(month, deduction_context['actor'])
    totals = get_month_totals(result['salary_month'], employee.pk)
    fixed_line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name=fixed_type.name,
    )
    percentage_line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name=percentage_type.name,
    )

    assert fixed_line.amount == 150
    assert fixed_line.rate_or_percentage == Decimal('150.0000')
    assert percentage_line.amount == 500
    assert percentage_line.rate_or_percentage == Decimal('5.0000')
    assert totals == {'gross': 11000, 'total_deductions': 650, 'net': 10350}
    assert percentage_line.calculation_snapshot['calculation_base'] == 10000


@pytest.mark.django_db
def test_slab_deduction_uses_configured_band(deduction_context):
    employee = deduction_context['employee']
    deduction_type = create_deduction_type(
        code='synthetic-slab',
        name='Synthetic slab deduction',
        calculation_type=DeductionType.CalculationType.SLAB,
        rate=None,
        slab_basis=DeductionType.SlabBasis.BASIC_PLUS_DA,
        slab_rates=[
            {'minimum': 0, 'maximum': 11000, 'amount': 250},
            {'minimum': 11001, 'maximum': None, 'amount': 400},
        ],
    )
    enrol(employee, deduction_type)

    result = process_salary_month(
        create_salary_month(),
        deduction_context['actor'],
    )
    line = SalaryLine.objects.get(
        salary_month=result['salary_month'],
        employee=employee,
        head_name=deduction_type.name,
    )

    assert line.amount == 250
    assert line.calculation_snapshot['calculation_base'] == 11000


@pytest.mark.django_db
def test_employee_amount_and_percentage_overrides_are_used(deduction_context):
    employee = deduction_context['employee']
    fixed_type = create_deduction_type(
        code='synthetic-fixed-override',
        name='Synthetic fixed override',
        rate=None,
        rate_status=DeductionType.RateStatus.TO_CONFIRM,
    )
    percentage_type = create_deduction_type(
        code='synthetic-percentage-override',
        name='Synthetic percentage override',
        calculation_type=DeductionType.CalculationType.PERCENTAGE_BASIC_DA,
        rate=None,
        rate_status=DeductionType.RateStatus.TO_CONFIRM,
        order=20,
    )
    enrol(employee, fixed_type, amount_override=100)
    enrol(employee, percentage_type, percentage_override=Decimal('2.5000'))

    result = process_salary_month(
        create_salary_month(),
        deduction_context['actor'],
    )

    assert result['processed_employee_count'] == 1
    assert SalaryLine.objects.get(
        salary_month=result['salary_month'],
        employee=employee,
        head_name=fixed_type.name,
    ).amount == 100
    assert SalaryLine.objects.get(
        salary_month=result['salary_month'],
        employee=employee,
        head_name=percentage_type.name,
    ).amount == 275


@pytest.mark.django_db
def test_unconfirmed_rate_blocks_employee_salary(deduction_context):
    employee = deduction_context['employee']
    deduction_type = create_deduction_type(
        code='synthetic-unconfirmed',
        name='Synthetic unconfirmed deduction',
        calculation_type=DeductionType.CalculationType.PERCENTAGE_BASIC,
        rate=None,
        rate_status=DeductionType.RateStatus.TO_CONFIRM,
    )
    enrol(employee, deduction_type)
    month = create_salary_month()

    result = process_salary_month(month, deduction_context['actor'])

    assert result['processed_employee_count'] == 0
    assert result['issues'][0]['employee_code'] == employee.employee_code
    assert 'rate is to be confirmed' in result['issues'][0]['reason']
    assert not SalaryLine.objects.filter(salary_month=month).exists()


@pytest.mark.django_db
def test_nps_employer_contribution_is_recorded_separately(deduction_context):
    employee = deduction_context['employee']
    nps_type = create_deduction_type(
        code='nps-employee',
        name='NPS employee contribution',
        calculation_type=DeductionType.CalculationType.PERCENTAGE_BASIC_DA,
        rate=Decimal('5.0000'),
        employer_rate=Decimal('10.0000'),
    )
    enrol(employee, nps_type, reference='SYNTHETIC-PRAN')
    month = create_salary_month()

    result = process_salary_month(month, deduction_context['actor'])
    employee_line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        side=SalaryLine.Side.DEBIT,
        head_name=nps_type.name,
    )
    employer_line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        side=SalaryLine.Side.EMPLOYER,
    )
    totals = get_month_totals(result['salary_month'], employee.pk)

    assert employee_line.amount == 550
    assert employer_line.amount == 1100
    assert employer_line.calculation_snapshot['contribution'] == 'employer'
    assert totals == {'gross': 11000, 'total_deductions': 550, 'net': 10450}
    payslip = payslips_pdf(result['salary_month'])
    assert payslip.content.startswith(b'%PDF')
    assert b'/Type /Page' in payslip.content


@pytest.mark.django_db
def test_loan_installments_reduce_balance_and_stop_at_zero(deduction_context):
    employee = deduction_context['employee']
    account = LoanAccount.objects.create(
        employee=employee,
        loan_type='Synthetic advance',
        sanctioned_amount=1500,
        installment_amount=1000,
        number_of_installments=2,
        start_month=date(2025, 3, 1),
    )
    march = create_salary_month(date(2025, 3, 1))
    march_result = process_salary_month(march, deduction_context['actor'])
    account.refresh_from_db()

    assert account.recovered_so_far == 1000
    assert account.balance == 500
    assert account.status == LoanAccount.Status.ACTIVE
    assert LoanRecovery.objects.get(
        loan_account=account,
        salary_month=march_result['salary_month'],
    ).amount == 1000

    process_salary_month(march, deduction_context['actor'])
    account.refresh_from_db()
    assert account.recovered_so_far == 1000
    assert account.balance == 500
    assert LoanRecovery.objects.filter(
        loan_account=account,
        salary_month=march,
    ).count() == 1

    april = create_salary_month(date(2025, 4, 1))
    process_salary_month(april, deduction_context['actor'])
    account.refresh_from_db()

    assert account.recovered_so_far == 1500
    assert account.balance == 0
    assert account.status == LoanAccount.Status.COMPLETED
    assert not LoanAccount.objects.filter(
        pk=account.pk,
        status=LoanAccount.Status.ACTIVE,
        balance__gt=0,
    ).exists()
    assert [row['amount'] for row in account.schedule()] == [1000, 500]


@pytest.mark.django_db
def test_deduction_schedule_excel_and_pdf_show_employee_and_total(deduction_context):
    employee = deduction_context['employee']
    deduction_type = create_deduction_type()
    enrol(employee, deduction_type)
    month = create_salary_month()
    process_salary_month(month, deduction_context['actor'])
    month.refresh_from_db()

    workbook = load_workbook(
        BytesIO(deduction_schedule_excel(month, deduction_type).content),
        read_only=True,
    )
    sheet = workbook.active
    assert sheet['A3'].value == 'Employee Code'
    assert sheet['A4'].value == employee.employee_code
    assert sheet['C4'].value == 150
    assert sheet['C5'].value == 150

    pdf = deduction_schedule_pdf(month, deduction_type)
    assert pdf['Content-Type'] == 'application/pdf'
    assert pdf.content.startswith(b'%PDF')


@pytest.mark.django_db
def test_seeded_deduction_examples_have_no_rates():
    types = DeductionType.objects.filter(
        code__in=(
            'pf-gpf-kasepf',
            'nps-employee',
            'gpais',
            'state-life-insurance',
            'family-benefit-scheme',
            'lic-premium',
            'medisep',
            'professional-tax',
            'society-recovery',
            'union-subscription',
        ),
        effective_from__isnull=True,
    )

    assert types.count() == 10
    assert all(
        item.rate is None
        and item.employer_rate is None
        and item.slab_rates == []
        and item.rate_status == DeductionType.RateStatus.TO_CONFIRM
        for item in types
    )


@pytest.mark.django_db
def test_deduction_admin_changes_are_audited(deduction_context):
    deduction_type = create_deduction_type()
    deduction_type.name = 'Updated synthetic deduction'
    request = RequestFactory().post('/admin/deductions/deductiontype/')
    request.user = deduction_context['actor']
    model_admin = DeductionTypeAdmin(DeductionType, admin.site)

    model_admin.save_model(
        request,
        deduction_type,
        SimpleNamespace(changed_data=['name']),
        change=True,
    )

    audit = AuditLog.objects.get(
        app_label='deductions',
        object_id=str(deduction_type.pk),
    )
    assert audit.action == 'deductiontype.updated'
    assert audit.details['changed_fields'] == ['name']


@pytest.mark.django_db
def test_deductions_module_can_be_switched_off(deduction_context):
    module = Module.objects.get(app_label='deductions')
    assert module.depends_on == ['core', 'employee', 'salary']
    module.enabled = False
    module.save(update_fields=('enabled',))

    response = Client().get('/admin/deductions/deductiontype/')

    assert response.status_code == 503
    assert response.content.decode() == module.disabled_message


@pytest.mark.django_db
def test_deduction_admin_and_schedule_pages_load(deduction_context):
    user = get_user_model().objects.create(
        username='synthetic-deductions-admin',
        is_staff=True,
        is_superuser=True,
    )
    user.account_profile.must_change_password = False
    user.account_profile.save(update_fields=('must_change_password',))
    client = Client()
    client.force_login(user)

    assert client.get('/admin/deductions/deductiontype/add/').status_code == 200
    response = client.get('/admin/deductions/deductiontype/schedule/')
    assert response.status_code == 200
    assert b'Deduction remittance schedule' in response.content
