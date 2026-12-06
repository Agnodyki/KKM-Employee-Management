from datetime import date

import pytest
from django.core.management import call_command, CommandError

from deductions.models import LoanAccount
from employee.models import (
    Department,
    Designation,
    Employee,
    EmployeeOption,
)
from leave.services import get_leave_balance
from salary.models import SalaryEmployeeInput


@pytest.mark.django_db
def test_seed_demo_creates_twelve_marked_invented_employees(capsys):
    call_command('seed_demo')

    employees = Employee.objects.filter(is_demo=True)
    assert employees.count() == 12
    assert not Employee.objects.filter(is_demo=False).exists()
    assert employees.filter(employee_code='DEMO-001').exists()
    assert employees.filter(name__icontains='DEMO Dr. CAS Due').exists()
    assert employees.filter(name__icontains='DEMO Principal').exists()
    assert employees.filter(name__icontains='DEMO Ministerial Clerk').exists()

    loan_employee = employees.get(employee_code='DEMO-008')
    loan = LoanAccount.objects.get(employee=loan_employee)
    assert loan.balance == 1_500
    lop_input = SalaryEmployeeInput.objects.get(
        employee__employee_code='DEMO-007',
        salary_month__month__year=2099,
        salary_month__month__month=5,
    )
    assert lop_input.loss_of_pay_days == 2
    assert get_leave_balance(
        employees.get(employee_code='DEMO-007'),
        'demo-leave',
        as_of=lop_input.salary_month.month,
    ) == 20
    assert '12 invented DEMO employees' in capsys.readouterr().out


@pytest.mark.django_db
def test_seed_demo_refuses_real_employees_without_creating_sample_data():
    options = {}
    for kind, code in (
        ('salutation', 'mr'),
        ('sex', 'other'),
        ('category', 'teaching'),
        ('status', 'active'),
    ):
        options[code], _created = EmployeeOption.objects.get_or_create(
            kind=kind,
            code=code,
            defaults={'label': f'DEMO test {code}'},
        )
    Employee.objects.create(
        employee_code='REAL-001',
        salutation=options['mr'],
        name='Invented test employee, not a demo record',
        date_of_birth=date(1990, 1, 1),
        sex=options['other'],
        date_of_joining=date(2020, 1, 1),
        category=options['teaching'],
        designation=Designation.objects.create(name='DEMO test designation'),
        department=Department.objects.create(name='DEMO test department'),
        status=options['active'],
    )

    with pytest.raises(CommandError, match='real employees exist'):
        call_command('seed_demo')

    assert Employee.objects.count() == 1
