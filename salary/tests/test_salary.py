from datetime import date
from decimal import Decimal
import re
from io import BytesIO
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, RequestFactory
from openpyxl import load_workbook

from core.admin import AuditLogAdmin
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
from salary.admin import (
    SalaryEmployeeInputAdmin,
    SalaryLineAdmin,
    SalaryMonthAdmin,
)
from salary.models import (
    SalaryConfiguration,
    SalaryEmployeeInput,
    SalaryLine,
    SalaryMonth,
)
from salary.reports import bank_transfer_excel, pay_bill_excel, payslips_pdf
from salary.services import (
    approve_locked_month_amendment,
    calculate_da_amount,
    calculate_loss_of_pay_amount,
    get_month_totals,
    lock_salary_month,
    process_salary_month,
)


@pytest.fixture
def salary_context(db):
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

    department = Department.objects.create(name='Synthetic Salary Department')
    employee_designation = EmployeeDesignation.objects.create(
        name='Synthetic Salary Lecturer',
    )
    version = PayScaleVersion.objects.create(
        name='Synthetic salary test scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic test order',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='TEST',
        name='Synthetic test level',
    )
    pay_designation = PayDesignation.objects.create(
        name='Synthetic salary test designation',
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
    configuration, _created = SalaryConfiguration.objects.get_or_create(
        pk=1,
        defaults={
            'institution_name': 'Synthetic Test Institution',
            'da_rounding_rule': SalaryConfiguration.RoundingRule.HALF_UP,
        },
    )
    configuration.da_rounding_rule = SalaryConfiguration.RoundingRule.HALF_UP
    configuration.save()
    actor = get_user_model().objects.create_user(username='synthetic-payroll-user')

    return {
        'options': options,
        'department': department,
        'employee_designation': employee_designation,
        'pay_designation': pay_designation,
        'level': level,
        'cell': cell,
        'actor': actor,
    }


def create_test_employee(salary_context, employee_code='TEST-EMP-001'):
    employee = Employee.objects.create(
        employee_code=employee_code,
        salutation=salary_context['options']['mr'],
        name=f'Synthetic Employee {employee_code}',
        date_of_birth=date(1990, 1, 1),
        sex=salary_context['options']['other'],
        date_of_joining=date(2020, 1, 1),
        category=salary_context['options']['teaching'],
        designation=salary_context['employee_designation'],
        department=salary_context['department'],
        status=salary_context['options']['active'],
        bank_name='Synthetic Test Bank',
        account_number='SYNTHETIC-ACCOUNT',
        ifsc='SYNTHETIC-IFSC',
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=salary_context['pay_designation'],
        pay_level=salary_context['level'],
        pay_matrix=salary_context['cell'],
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic employee assignment',
    )
    assignment.full_clean()
    assignment.save()
    return employee


def create_salary_month():
    return SalaryMonth.objects.create(month=date(2025, 3, 1))


def create_test_da_rate(percentage=Decimal('10.0000')):
    return DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=percentage,
        effective_from=date(2025, 3, 1),
        payable_from=date(2025, 3, 1),
        order_reference='Synthetic test DA order',
    )


@pytest.mark.django_db
def test_processing_calculates_gross_net_and_preserves_manual_lines(salary_context):
    employee = create_test_employee(salary_context)
    create_test_da_rate()
    month = create_salary_month()
    manual_credit = SalaryLine(
        employee=employee,
        salary_month=month,
        side=SalaryLine.Side.CREDIT,
        head_name='Synthetic arrears',
        amount=200,
        reason='Synthetic arrears test',
        is_manual=True,
    )
    manual_credit.full_clean()
    manual_credit.save()
    manual_debit = SalaryLine(
        employee=employee,
        salary_month=month,
        side=SalaryLine.Side.DEBIT,
        head_name='Synthetic deduction',
        amount=300,
        reason='Synthetic deduction test',
        is_manual=True,
    )
    manual_debit.full_clean()
    manual_debit.save()

    result = process_salary_month(month, salary_context['actor'])
    totals = get_month_totals(result['salary_month'], employee.pk)

    assert result['processed_employee_count'] == 1
    assert result['issues'] == []
    assert totals == {'gross': 12400, 'total_deductions': 300, 'net': 12100}
    da_line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name='DA',
    )
    assert da_line.rate_or_percentage == Decimal('10.0000')
    assert da_line.calculation_snapshot['scheme'] == PayScheme.UGC_TEACHING
    assert SalaryLine.objects.filter(salary_month=month, is_manual=True).count() == 2
    assert AuditLog.objects.filter(action='salary.month.processed').exists()


@pytest.mark.django_db
def test_missing_da_skips_employee_and_reports_reason(salary_context):
    employee = create_test_employee(salary_context)
    month = create_salary_month()
    DARate.objects.all().delete()

    result = process_salary_month(month, salary_context['actor'])

    assert result['processed_employee_count'] == 0
    assert result['skipped_employee_count'] == 1
    assert result['issues'] == [{
        'employee_code': employee.employee_code,
        'employee_name': employee.name,
        'reason': 'No DA rate is available for UGC teaching.',
    }]
    assert not SalaryLine.objects.filter(salary_month=month).exists()
    with pytest.raises(ValidationError, match='Resolve all processing issues'):
        lock_salary_month(month, salary_context['actor'])


@pytest.mark.django_db
def test_assignment_not_valid_on_first_is_reported_instead_of_using_zero(salary_context):
    employee = Employee.objects.create(
        employee_code='TEST-NO-ASSIGNMENT',
        salutation=salary_context['options']['mr'],
        name='Synthetic Employee Without Assignment',
        date_of_birth=date(1990, 1, 1),
        sex=salary_context['options']['other'],
        date_of_joining=date(2020, 1, 1),
        category=salary_context['options']['teaching'],
        designation=salary_context['employee_designation'],
        department=salary_context['department'],
        status=salary_context['options']['active'],
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=salary_context['pay_designation'],
        pay_level=salary_context['level'],
        pay_matrix=salary_context['cell'],
        effective_from=date(2025, 3, 15),
        order_reference='Synthetic mid-month assignment',
    )
    assignment.full_clean()
    assignment.save()
    create_test_da_rate()
    month = create_salary_month()

    result = process_salary_month(month, salary_context['actor'])

    assert result['issues'][0]['employee_code'] == employee.employee_code
    assert result['issues'][0]['reason'] == 'No pay assignment covers this month.'
    assert not SalaryLine.objects.filter(salary_month=month).exists()


@pytest.mark.django_db
def test_loss_of_pay_is_prorated_over_calendar_days(salary_context):
    employee = create_test_employee(salary_context)
    create_test_da_rate()
    month = create_salary_month()
    SalaryEmployeeInput.objects.create(
        salary_month=month,
        employee=employee,
        loss_of_pay_days=3,
    )

    result = process_salary_month(month, salary_context['actor'])
    lop_line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name='Loss of Pay',
    )

    assert lop_line.amount == 1065
    assert lop_line.calculation_snapshot == {
        'loss_of_pay_days': 3,
        'calendar_days': 31,
        'rounding_rule': SalaryConfiguration.RoundingRule.HALF_UP,
    }
    assert get_month_totals(result['salary_month'], employee.pk)['net'] == 11135
    assert calculate_loss_of_pay_amount(
        11000,
        3,
        31,
        SalaryConfiguration.RoundingRule.HALF_UP,
    ) == 1065


@pytest.mark.django_db
def test_da_rounding_uses_configured_rule():
    assert calculate_da_amount(
        100,
        Decimal('0.5'),
        SalaryConfiguration.RoundingRule.HALF_UP,
    ) == 1
    assert calculate_da_amount(
        100,
        Decimal('0.5'),
        SalaryConfiguration.RoundingRule.HALF_EVEN,
    ) == 0


@pytest.mark.django_db
def test_locked_month_requires_reasoned_admin_approval_before_changes(salary_context):
    employee = create_test_employee(salary_context)
    create_test_da_rate()
    month = create_salary_month()
    input_row = SalaryEmployeeInput.objects.create(
        salary_month=month,
        employee=employee,
        loss_of_pay_days=0,
    )
    process_salary_month(month, salary_context['actor'])
    locked_month = lock_salary_month(month, salary_context['actor'])

    assert AuditLog.objects.filter(action='salary.month.locked').exists()
    locked_month.month = date(2025, 4, 1)
    with pytest.raises(ValidationError, match='Admin approval'):
        locked_month.save()
    line = SalaryLine.objects.get(
        salary_month=month,
        employee=employee,
        head_name='Basic Pay',
    )
    with pytest.raises(ValidationError, match='Admin approval'):
        line.save()
    with pytest.raises(ValidationError, match='Admin approval'):
        input_row.delete()

    admin_user = get_user_model().objects.create(
        username='synthetic-salary-admin',
        is_staff=True,
        is_superuser=True,
    )
    approval = approve_locked_month_amendment(
        locked_month,
        admin_user,
        'Synthetic correction reason',
    )

    assert approval.reason == 'Synthetic correction reason'
    assert approval.approved_by == admin_user
    locked_month.refresh_from_db()
    assert locked_month.status == SalaryMonth.Status.DRAFT
    assert AuditLog.objects.filter(
        action='salary.month.amendment_approved',
    ).exists()


@pytest.mark.django_db
def test_unchanged_lop_input_does_not_reopen_processed_month(salary_context):
    employee = create_test_employee(salary_context)
    create_test_da_rate()
    month = create_salary_month()
    process_salary_month(month, salary_context['actor'])
    SalaryEmployeeInput.objects.create(
        salary_month=month,
        employee=employee,
        loss_of_pay_days=0,
    )
    input_row = SalaryEmployeeInput.objects.select_related('salary_month').get(
        salary_month=month,
        employee=employee,
    )
    request = RequestFactory().post('/admin/salary/salaryemployeeinput/')
    request.user = salary_context['actor']
    model_admin = SalaryEmployeeInputAdmin(SalaryEmployeeInput, admin.site)

    model_admin.save_model(
        request,
        input_row,
        SimpleNamespace(changed_data=[]),
        change=True,
    )

    month.refresh_from_db()
    assert month.status == SalaryMonth.Status.PROCESSED

    input_row.loss_of_pay_days = 1
    model_admin.save_model(
        request,
        input_row,
        SimpleNamespace(changed_data=['loss_of_pay_days']),
        change=True,
    )
    month.refresh_from_db()
    assert month.status == SalaryMonth.Status.DRAFT
    assert AuditLog.objects.filter(
        action='salary.month.reopened_for_reprocessing',
    ).exists()


@pytest.mark.django_db
def test_salary_module_is_disabled_and_depends_on_required_modules():
    module = Module.objects.get(app_label='salary')

    assert module.enabled is False
    assert module.depends_on == ['core', 'employee', 'payscale']
    assert Client().get('/admin/salary/salarymonth/').status_code == 503


@pytest.mark.django_db
def test_non_tax_roles_cannot_view_tax_salary_data(salary_context):
    employee = create_test_employee(salary_context)
    month = create_salary_month()
    tax_line = SalaryLine.objects.create(
        employee=employee,
        salary_month=month,
        side=SalaryLine.Side.DEBIT,
        head_name='Income Tax TDS',
        amount=100,
    )
    SalaryLine.objects.create(
        employee=employee,
        salary_month=month,
        side=SalaryLine.Side.CREDIT,
        head_name='Synthetic taxable allowance',
        amount=1000,
        taxable=True,
    )
    AuditLog.objects.create(
        actor=salary_context['actor'],
        action='tax.declaration.updated',
        app_label='incometax',
    )
    AuditLog.objects.create(
        actor=salary_context['actor'],
        action='salary.month.processed',
        app_label='salary',
    )
    visible_log = AuditLog.objects.create(
        actor=salary_context['actor'],
        action='salary.month.locked',
        app_label='salary',
    )
    request = RequestFactory().get('/admin/')
    request.user = salary_context['actor']
    line_admin = SalaryLineAdmin(SalaryLine, admin.site)
    audit_admin = AuditLogAdmin(AuditLog, admin.site)

    assert 'taxable' not in line_admin.get_list_display(request)
    assert all(
        'taxable' not in options['fields']
        for _title, options in line_admin.get_fieldsets(request)
    )
    assert list(line_admin.get_queryset(request)) == [
        SalaryLine.objects.get(
            employee=employee,
            salary_month=month,
            head_name='Synthetic taxable allowance',
        ),
    ]
    assert list(audit_admin.get_queryset(request)) == [visible_log]
    assert tax_line not in line_admin.get_queryset(request)

    month_admin = SalaryMonthAdmin(SalaryMonth, admin.site)
    summary = month_admin.processing_issues_summary(SimpleNamespace(
        processing_issues=[
            {
                'employee_code': employee.employee_code,
                'employee_name': employee.name,
                'reason': 'No income tax declaration exists.',
            },
        ],
    ))
    assert summary == [{
        'reason': 'Tax calculation needs attention from an Admin or Officer.',
    }]


@pytest.mark.django_db
def test_reports_generate_payslip_and_workbooks(salary_context):
    employee = create_test_employee(salary_context)
    create_test_employee(salary_context, employee_code='TEST-EMP-002')
    create_test_da_rate()
    month = create_salary_month()
    process_salary_month(month, salary_context['actor'])
    month.refresh_from_db()

    payslip = payslips_pdf(month)
    assert payslip['Content-Type'] == 'application/pdf'
    # The default payslip layout places two A5 slips side by side on one A4 page.
    assert len(re.findall(rb'/Type\s*/Page\b', payslip.content)) == 1

    pay_bill = load_workbook(BytesIO(pay_bill_excel(month).content), read_only=True)
    assert pay_bill.active['A3'].value == 'Employee Code'
    assert pay_bill.active['A4'].value == employee.employee_code

    bank_statement = load_workbook(
        BytesIO(bank_transfer_excel(month).content),
        read_only=True,
    )
    assert bank_statement.active['A3'].value == 'Employee Code'
    assert bank_statement.active['A4'].value == employee.employee_code
