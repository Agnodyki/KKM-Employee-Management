from datetime import date
from types import SimpleNamespace

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import resolve

from core.models import AuditLog
from employee.admin import DesignationAdmin, EmployeeAdmin
from employee.models import (
    Department,
    Designation,
    Employee,
    EmployeeOption,
    RetirementAgeRule,
)


@pytest.fixture
def employee_lists(db):
    options = {}
    for kind, code, label in (
        (EmployeeOption.Kind.SALUTATION, 'dr', 'Dr.'),
        (EmployeeOption.Kind.SALUTATION, 'mr', 'Mr.'),
        (EmployeeOption.Kind.SEX, 'other', 'Other'),
        (EmployeeOption.Kind.CATEGORY, 'teaching', 'Teaching'),
        (EmployeeOption.Kind.STATUS, 'active', 'Active'),
    ):
        options[code], _ = EmployeeOption.objects.get_or_create(
            kind=kind,
            code=code,
            defaults={'label': label},
        )
    designation = Designation.objects.create(name='Sample Lecturer')
    department = Department.objects.create(name='Sample Studies')
    RetirementAgeRule.objects.create(
        age_years=60,
        effective_from=date(2000, 1, 1),
        order_reference='Sample policy reference',
    )
    return {
        **options,
        'designation': designation,
        'department': department,
    }


def build_employee(lists, **overrides):
    values = {
        'employee_code': 'SAMPLE-001',
        'salutation': lists['mr'],
        'name': 'Sample Person',
        'date_of_birth': date(2000, 2, 29),
        'sex': lists['other'],
        'date_of_joining': date(2025, 1, 1),
        'category': lists['teaching'],
        'designation': lists['designation'],
        'department': lists['department'],
        'status': lists['active'],
    }
    values.update(overrides)
    return Employee(**values)


@pytest.mark.django_db
def test_dr_salutation_derives_phd_flag_and_phd_date_is_optional(employee_lists):
    employee = build_employee(employee_lists, salutation=employee_lists['dr'])
    employee.full_clean()

    assert employee.is_phd_holder is True
    assert employee.phd_date is None


@pytest.mark.django_db
def test_dr_rule_uses_stable_code_when_label_is_edited(employee_lists):
    salutation = employee_lists['dr']
    salutation.label = 'Doctor'
    salutation.save()
    employee = build_employee(employee_lists, salutation=salutation)

    assert employee.is_phd_holder is True


@pytest.mark.django_db
def test_non_dr_salutation_does_not_set_phd_flag(employee_lists):
    employee = build_employee(employee_lists)
    employee.full_clean()

    assert employee.is_phd_holder is False


@pytest.mark.django_db
def test_retirement_date_uses_effective_age_rule_and_handles_leap_day(employee_lists):
    employee = build_employee(employee_lists)
    assert employee.retirement_date == date(2060, 2, 29)

    RetirementAgeRule.objects.create(
        age_years=65,
        effective_from=date(2024, 1, 1),
        order_reference='Updated sample policy',
    )
    assert employee.retirement_date == date(2065, 2, 28)


@pytest.mark.django_db
def test_employee_requires_retirement_rule_effective_on_joining_date(employee_lists):
    RetirementAgeRule.objects.all().delete()
    employee = build_employee(employee_lists)

    with pytest.raises(ValidationError, match='retirement-age rule'):
        employee.full_clean()


@pytest.mark.django_db
def test_employee_admin_writes_audit_without_sensitive_values(employee_lists):
    user = get_user_model().objects.create_user(username='sample-admin')
    employee = build_employee(
        employee_lists,
        pan='SAMPLE-PAN-NOT-REAL',
    )
    employee.full_clean()
    request = RequestFactory().post('/admin/employee/employee/add/')
    request.user = user
    form = SimpleNamespace(changed_data=['employee_code', 'pan'])
    model_admin = EmployeeAdmin(Employee, admin.site)

    model_admin.save_model(request, employee, form, change=False)

    audit = AuditLog.objects.get(app_label='employee', object_id=str(employee.pk))
    assert audit.action == 'employee.created'
    assert audit.details['changed_fields'] == ['employee_code', 'pan']
    assert 'SAMPLE-PAN-NOT-REAL' not in str(audit.details)


@pytest.mark.django_db
def test_employee_list_admin_changes_are_audited(employee_lists):
    user = get_user_model().objects.create_user(username='sample-list-admin')
    designation = employee_lists['designation']
    designation.name = 'Updated Sample Lecturer'
    request = RequestFactory().post('/admin/employee/designation/')
    request.user = user
    form = SimpleNamespace(changed_data=['name'])

    DesignationAdmin(Designation, admin.site).save_model(
        request,
        designation,
        form,
        change=True,
    )

    audit = AuditLog.objects.get(
        app_label='employee',
        object_id=str(designation.pk),
    )
    assert audit.action == 'designation.updated'
    assert audit.details['changed_fields'] == ['name']


@pytest.mark.django_db
def test_disabled_employee_module_blocks_admin_route(client):
    from core.models import Module

    module = Module.objects.get(app_label='employee')
    module.enabled = False
    module.save(update_fields=('enabled',))

    response = client.get('/admin/employee/employee/')

    assert response.status_code == 503
    assert response.content.decode() == module.disabled_message


@pytest.mark.django_db
def test_employee_form_hides_disabled_options_but_keeps_existing_selection(employee_lists):
    salutation = employee_lists['mr']
    salutation.enabled = False
    salutation.save(update_fields=('enabled',))
    model_admin = EmployeeAdmin(Employee, admin.site)
    factory = RequestFactory()

    add_request = factory.get('/admin/employee/employee/add/')
    add_request.resolver_match = resolve('/admin/employee/employee/add/')
    add_field = model_admin.formfield_for_foreignkey(
        Employee._meta.get_field('salutation'),
        add_request,
    )
    assert salutation.pk not in add_field.queryset.values_list('pk', flat=True)

    employee = build_employee(employee_lists)
    employee.save()
    change_request = factory.get(f'/admin/employee/employee/{employee.pk}/change/')
    change_request.resolver_match = resolve(
        f'/admin/employee/employee/{employee.pk}/change/'
    )
    change_field = model_admin.formfield_for_foreignkey(
        Employee._meta.get_field('salutation'),
        change_request,
    )
    assert salutation.pk in change_field.queryset.values_list('pk', flat=True)


@pytest.mark.django_db
def test_employee_admin_accepts_day_first_dates(employee_lists):
    model_admin = EmployeeAdmin(Employee, admin.site)
    request = RequestFactory().get('/admin/employee/employee/add/')
    request.user = get_user_model().objects.create_user(username='date-admin')
    form = model_admin.get_form(request)()

    assert form.fields['date_of_birth'].clean('16/11/1979') == date(1979, 11, 16)
