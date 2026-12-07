from datetime import date
from decimal import Decimal
from io import BytesIO
import re

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from openpyxl import Workbook

from core.models import AuditLog, Module
from core.services import set_module_enabled
from payscale.models import (
    AllowanceType,
    DARate,
    Designation,
    EmployeePayAssignment,
    PayLevel,
    PayMatrix,
    PayScaleVersion,
    PayScheme,
    format_percentage,
    get_da_percentage,
)
from payscale.services import save_matrix_rows, validate_matrix_workbook
from employee.models import (
    Department,
    Designation as EmployeeDesignation,
    Employee,
    EmployeeOption,
    RetirementAgeRule,
)


@pytest.fixture
def version_and_level(db):
    version = PayScaleVersion.objects.create(
        name='Synthetic test version',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2025, 1, 1),
        order_reference='Synthetic test reference',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='TEST',
        name='Synthetic test level',
    )
    return version, level


@pytest.mark.django_db
def test_only_requested_ugc_entry_cells_are_seeded():
    version = PayScaleVersion.objects.get(name='UGC 2016 (7th)')
    cells = PayMatrix.objects.filter(level__scale_version=version).select_related(
        'level'
    )

    assert {
        cell.level.level_code: cell.basic_pay
        for cell in cells
    } == {
        '10': 57700,
        '11': 68900,
        '12': 79800,
        '13A': 131400,
        '14': 144200,
        '15': 182200,
    }
    assert all(
        cell.cell_number == 1
        and cell.verification_status == PayMatrix.VerificationStatus.TO_VERIFY
        for cell in cells
    )
    assert DARate.objects.filter(scheme=PayScheme.KERALA_STATE).count() == 11
    assert DARate.objects.filter(scheme=PayScheme.UGC_TEACHING).count() == 18
    assert AllowanceType.objects.filter(name='House Rent Allowance').count() == 8


@pytest.mark.django_db
def test_da_lookup_returns_none_before_any_rate_exists():
    assert get_da_percentage(PayScheme.UGC_TEACHING, date(2015, 12, 1)) is None


@pytest.mark.parametrize(
    ('value', 'expected'),
    [(Decimal('37.0000'), '37%'), (Decimal('37.5000'), '37.5%')],
)
def test_percentage_display_removes_padding_zeros(value, expected):
    assert format_percentage(value) == expected


@pytest.mark.django_db
def test_da_lookup_uses_scheme_and_payable_salary_month():
    DARate.objects.all().delete()
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('0.0'),
        effective_from=date(2025, 2, 14),
        payable_from=date(2025, 3, 1),
        order_reference='Synthetic DA test reference',
    )
    DARate.objects.create(
        scheme=PayScheme.KERALA_STATE,
        percentage=Decimal('1.0'),
        effective_from=date(2025, 2, 1),
        payable_from=date(2025, 2, 1),
        order_reference='Synthetic state DA test reference',
    )

    assert get_da_percentage(PayScheme.UGC_TEACHING, date(2025, 2, 1)) is None
    assert get_da_percentage(PayScheme.UGC_TEACHING, date(2025, 3, 1)) == Decimal('0.0')
    assert get_da_percentage(PayScheme.KERALA_STATE, date(2025, 3, 1)) == Decimal('1.0')


@pytest.mark.django_db
def test_da_lookup_uses_latest_payable_rate(version_and_level):
    _version, _level = version_and_level
    DARate.objects.all().delete()
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('0.0'),
        effective_from=date(2025, 1, 1),
        payable_from=date(2025, 1, 1),
        order_reference='Synthetic earlier rate',
    )
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('1.0'),
        effective_from=date(2025, 3, 10),
        payable_from=date(2025, 4, 1),
        order_reference='Synthetic later rate',
    )

    assert get_da_percentage(PayScheme.UGC_TEACHING, date(2025, 3, 1)) == Decimal('0.0')
    assert get_da_percentage(PayScheme.UGC_TEACHING, date(2025, 4, 1)) == Decimal('1.0')


def build_workbook(rows, headings=(
    'Level Code',
    'Cell Number',
    'Basic Pay',
    'Verification Status',
)):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Pay Matrix'
    sheet.append(headings)
    for row in rows:
        sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    return SimpleUploadedFile(
        'sample-pay-matrix.xlsx',
        output.getvalue(),
        content_type=(
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        ),
    )


@pytest.mark.django_db
def test_matrix_import_validates_and_previews_without_saving(version_and_level):
    version, _level = version_and_level
    upload = build_workbook([('TEST', 1, 57700, 'To verify')])

    rows, errors = validate_matrix_workbook(upload, version)

    assert errors == []
    assert rows[0]['basic_pay'] == 57700
    assert rows[0]['verification_status'] == PayMatrix.VerificationStatus.TO_VERIFY
    assert PayMatrix.objects.filter(level=_level).count() == 0


@pytest.mark.django_db
def test_matrix_import_rejects_duplicate_rows(version_and_level):
    version, _level = version_and_level
    upload = build_workbook([
        ('TEST', 1, 57700, 'To verify'),
        ('TEST', 1, 57700, 'To verify'),
    ])

    rows, errors = validate_matrix_workbook(upload, version)

    assert len(rows) == 1
    assert any('duplicate' in error for error in errors)
    assert PayMatrix.objects.filter(level=_level).count() == 0


@pytest.mark.django_db
def test_matrix_import_rejects_non_numeric_values(version_and_level):
    version, _level = version_and_level
    upload = build_workbook([('TEST', '1', 'not a number', 'To verify')])

    rows, errors = validate_matrix_workbook(upload, version)

    assert rows == []
    assert any('positive integer' in error for error in errors)


@pytest.mark.django_db
def test_matrix_import_saves_cells_and_audit_log(version_and_level):
    version, level = version_and_level
    actor = get_user_model().objects.create_user(username='synthetic-admin')
    rows = [{
        'level_id': level.pk,
        'level_code': 'TEST',
        'cell_number': 1,
        'basic_pay': 57700,
        'verification_status': PayMatrix.VerificationStatus.TO_VERIFY,
    }]

    saved = save_matrix_rows(version, rows, actor)

    assert saved[0].basic_pay == 57700
    assert saved[0].verification_status == PayMatrix.VerificationStatus.TO_VERIFY
    audit = AuditLog.objects.get(action='paymatrix.imported')
    assert audit.details['imported_rows'] == 1
    assert audit.details['scale_version'] == version.name


@pytest.mark.django_db
def test_matrix_import_never_overwrites_an_existing_cell(version_and_level):
    version, level = version_and_level
    PayMatrix.objects.create(
        level=level,
        cell_number=1,
        basic_pay=57700,
    )
    actor = get_user_model().objects.create_user(username='synthetic-admin')
    rows = [{
        'level_id': level.pk,
        'cell_number': 1,
        'basic_pay': 68900,
        'verification_status': PayMatrix.VerificationStatus.TO_VERIFY,
    }]

    with pytest.raises(ValidationError, match='new dated'):
        save_matrix_rows(version, rows, actor)

    assert PayMatrix.objects.get(level=level, cell_number=1).basic_pay == 57700


@pytest.mark.django_db
def test_module_switch_requires_core_and_employee_and_can_be_reversed():
    module = Module.objects.get(app_label='payscale')
    actor = get_user_model().objects.create(username='synthetic-module-admin')

    assert module.depends_on == ['core', 'employee']
    assert module.enabled is False
    set_module_enabled(module, True, actor)
    module.refresh_from_db()
    assert module.enabled is True

    set_module_enabled(module, False, actor)
    module.refresh_from_db()
    assert module.enabled is False


@pytest.mark.django_db
def test_employee_pay_assignment_validates_designation_level_and_cell():
    status = EmployeeOption.objects.get(kind='status', code='active')
    category = EmployeeOption.objects.get(kind='category', code='teaching')
    salutation = EmployeeOption.objects.get(kind='salutation', code='mr')
    sex = EmployeeOption.objects.get(kind='sex', code='other')
    department = Department.objects.create(name='Assignment Test Department')
    employee_designation = EmployeeDesignation.objects.create(
        name='Assignment Test Lecturer'
    )
    RetirementAgeRule.objects.create(
        age_years=60,
        effective_from=date(2000, 1, 1),
        order_reference='Synthetic retirement test reference',
    )
    employee = Employee.objects.create(
        employee_code='SAMPLE-PAY-001',
        salutation=salutation,
        name='Synthetic Employee',
        date_of_birth=date(2000, 1, 1),
        sex=sex,
        date_of_joining=date(2020, 1, 1),
        category=category,
        designation=employee_designation,
        department=department,
        status=status,
    )
    version = PayScaleVersion.objects.create(
        name='Assignment test scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic pay scale reference',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='TEST',
        name='Assignment test level',
    )
    designation = Designation.objects.create(
        name='Assignment Pay Designation',
        category='teaching',
        pay_level=level,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic designation reference',
    )
    cell = PayMatrix.objects.create(
        level=level,
        cell_number=1,
        basic_pay=57700,
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=designation,
        pay_level=level,
        pay_matrix=cell,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic appointment reference',
    )

    assignment.full_clean()
    assignment.save()
    assert employee.payscale_assignments.get() == assignment


@pytest.mark.django_db
def test_admin_import_page_previews_then_saves_cells(version_and_level):
    version, level = version_and_level
    module = Module.objects.get(app_label='payscale')
    module.enabled = True
    module.save(update_fields=('enabled',))
    user = get_user_model().objects.create(
        username='synthetic-pay-admin',
        is_staff=True,
        is_superuser=True,
    )
    user.account_profile.must_change_password = False
    user.account_profile.save(update_fields=('must_change_password',))
    client = Client()
    client.force_login(user)
    url = '/admin/payscale/paymatrix/import-matrix/'

    response = client.get(url)
    assert response.status_code == 200

    response = client.post(
        url,
        {
            'scale_version': version.pk,
            'workbook': build_workbook([('TEST', 1, 57700, 'To verify')]),
        },
    )
    assert response.status_code == 200
    assert b'Preview (1 cells)' in response.content
    token_match = re.search(
        rb'name="signed_preview" value="([^"]+)"',
        response.content,
    )
    assert token_match is not None

    response = client.post(
        url,
        {'confirm': '1', 'signed_preview': token_match.group(1).decode()},
    )
    assert response.status_code == 302
    cell = PayMatrix.objects.get(level=level, cell_number=1)
    assert cell.verification_status == PayMatrix.VerificationStatus.TO_VERIFY

    response = client.get(f'/admin/payscale/paymatrix/{cell.pk}/change/')
    assert response.status_code == 200
    assert b'verification_status' in response.content


@pytest.mark.django_db
def test_admin_import_validation_errors_keep_upload_form_available(version_and_level):
    version, _level = version_and_level
    Module.objects.filter(app_label='payscale').update(enabled=True)
    user = get_user_model().objects.create(
        username='synthetic-invalid-import-admin',
        is_staff=True,
        is_superuser=True,
    )
    user.account_profile.must_change_password = False
    user.account_profile.save(update_fields=('must_change_password',))
    client = Client()
    client.force_login(user)

    response = client.post(
        '/admin/payscale/paymatrix/import-matrix/',
        {
            'scale_version': version.pk,
            'workbook': build_workbook([('UNKNOWN', 1, 57700, 'To verify')]),
        },
    )

    assert response.status_code == 200
    assert b'unknown level code' in response.content
    assert b'name="workbook"' in response.content
    assert b'Save these cells' not in response.content
    assert PayMatrix.objects.filter(level__scale_version=version).count() == 0
