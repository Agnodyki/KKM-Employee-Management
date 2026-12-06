from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from annual.services import employee_annual_summary
from annual.reports import annual_grid_excel
from core.models import AuditLog, Module
from employee.models import Department, Designation, Employee, EmployeeOption
from incometax.imports import (
    blank_template_response,
    record_tax_import,
    validate_tax_workbook,
)
from incometax.models import (
    DeclaredTaxDeduction,
    EmployeeTaxDeclaration,
    TaxAgeGroup,
    TaxDeductionRule,
    TaxRegime,
    TaxRuleConfiguration,
    TaxRuleImport,
    TaxRuleParameter,
    TaxRuleRowStatus,
    TaxRuleSet,
    TaxSlab,
    TaxYear,
)
from incometax.reports import tax_statement_excel, tax_statement_pdf
from incometax.services import (
    active_rule_set_for_tax_year,
    activate_import,
    build_monthly_tds_line,
    calculate_regime_tax,
    rollback_tax_rule_set,
    tax_year_report,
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


TEMPLATE = 'Tax_Rules_Template_TY2026-27.xlsx'


def _employee():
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
    department = Department.objects.create(name='Synthetic Tax Department')
    designation = Designation.objects.create(name='Synthetic Tax Officer')
    return Employee.objects.create(
        employee_code='TAX-TEST-001',
        salutation=options['mr'],
        name='Synthetic Tax Employee',
        date_of_birth=date(1990, 1, 1),
        sex=options['other'],
        date_of_joining=date(2020, 1, 1),
        category=options['teaching'],
        designation=designation,
        department=department,
        status=options['active'],
        pan='SYNTHETIC-PAN',
    )


def _actor():
    return get_user_model().objects.get_or_create(
        username='synthetic-tax-auditor',
    )[0]


def _assign_payroll(employee):
    version = PayScaleVersion.objects.create(
        name='Synthetic tax payroll scale',
        scheme=PayScheme.UGC_TEACHING,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic payroll test order',
    )
    level = PayLevel.objects.create(
        scale_version=version,
        level_code='TAX',
        name='Synthetic tax level',
    )
    designation = PayDesignation.objects.create(
        name='Synthetic tax pay designation',
        category='teaching',
        pay_level=level,
        effective_from=date(2016, 1, 1),
        order_reference='Synthetic designation order',
    )
    matrix = PayMatrix.objects.create(
        level=level,
        cell_number=1,
        basic_pay=10_000,
        verification_status=PayMatrix.VerificationStatus.VERIFIED,
    )
    assignment = EmployeePayAssignment(
        employee=employee,
        designation=designation,
        pay_level=level,
        pay_matrix=matrix,
        effective_from=date(2020, 1, 1),
        order_reference='Synthetic employee pay assignment',
    )
    assignment.full_clean()
    assignment.save()
    DARate.objects.create(
        scheme=PayScheme.UGC_TEACHING,
        percentage=Decimal('10'),
        effective_from=date(2026, 4, 1),
        payable_from=date(2026, 4, 1),
        order_reference='Synthetic DA order',
    )
    SalaryConfiguration.objects.update_or_create(
        pk=1,
        defaults={
            'institution_name': 'Synthetic Tax Institution',
            'da_rounding_rule': SalaryConfiguration.RoundingRule.HALF_UP,
        },
    )


def _workbook_upload(
    *,
    verified=False,
    gap=False,
    source=None,
    effective_from=None,
):
    with open(TEMPLATE, 'rb') as template_file:
        workbook = load_workbook(template_file)
    if verified:
        for sheet_name, column, marker in (
            ('Slabs New', 6, 1),
            ('Slabs Old', 7, 1),
            ('Parameters', 6, 1),
            ('Surcharge', 4, 1),
            ('Deductions', 9, 1),
            ('Forms', 5, 1),
        ):
            sheet = workbook[sheet_name]
            for row_number in range(2, sheet.max_row + 1):
                if sheet.cell(row_number, marker).value not in (None, ''):
                    sheet.cell(row_number, column).value = 'Verified'
        for row_number in range(2, workbook['Rule Set'].max_row + 1):
            field_name = workbook['Rule Set'].cell(row_number, 1).value
            if field_name == 'Verified on':
                workbook['Rule Set'].cell(row_number, 2).value = date(2026, 4, 1)
            elif field_name == 'Verified by':
                workbook['Rule Set'].cell(row_number, 2).value = 'Synthetic verifier'
            elif field_name == 'Effective from' and effective_from:
                workbook['Rule Set'].cell(row_number, 2).value = effective_from
            elif field_name == 'Source of rules' and source:
                workbook['Rule Set'].cell(row_number, 2).value = source
    if gap:
        workbook['Slabs New'].cell(3, 1).value += 100
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return SimpleUploadedFile(
        'Synthetic_Tax_Rules.xlsx',
        stream.getvalue(),
        content_type=(
            'application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet'
        ),
    )


def _record_upload(upload, actor):
    payload, errors = validate_tax_workbook(upload)
    assert not errors
    return record_tax_import(upload, actor, payload, errors)


def _create_active_test_rules(tax_year):
    actor = _actor()
    record = TaxRuleImport.objects.create(
        file='tax_rules/imports/synthetic-rules.xlsx',
        file_name='Synthetic_Rules.xlsx',
        file_sha256='0' * 64,
        validated_data={},
        imported_by=actor,
        status=TaxRuleImport.Status.ACTIVATED,
    )
    rule_set = TaxRuleSet.objects.create(
        tax_year=tax_year,
        name='Synthetic verified rules',
        version=1,
        effective_from=tax_year.start_date,
        applicable_act='Synthetic test data',
        source='Synthetic test source',
        verified_on=tax_year.start_date,
        verified_by='Synthetic verifier',
        active=True,
        source_import=record,
    )
    for regime, age_group in (
        (TaxRegime.NEW, ''),
        (TaxRegime.OLD, TaxAgeGroup.BELOW_60),
        (TaxRegime.OLD, TaxAgeGroup.AGE_60_TO_79),
        (TaxRegime.OLD, TaxAgeGroup.AGE_80_AND_ABOVE),
    ):
        TaxSlab.objects.create(
            rule_set=rule_set,
            regime=regime,
            age_group=age_group,
            from_amount=0,
            to_amount=50_000,
            rate=Decimal('0.1'),
            status=TaxRuleRowStatus.VERIFIED,
        )
        TaxSlab.objects.create(
            rule_set=rule_set,
            regime=regime,
            age_group=age_group,
            from_amount=50_000,
            to_amount=None,
            rate=Decimal('0.2'),
            status=TaxRuleRowStatus.VERIFIED,
        )
    parameters = (
        ('STD_DED_NEW', TaxRegime.NEW, '0'),
        ('STD_DED_OLD', TaxRegime.OLD, '0'),
        ('REBATE_LIMIT_NEW', TaxRegime.NEW, '0'),
        ('REBATE_MAX_NEW', TaxRegime.NEW, '0'),
        ('REBATE_LIMIT_OLD', TaxRegime.OLD, '0'),
        ('REBATE_MAX_OLD', TaxRegime.OLD, '0'),
        ('CESS_RATE', TaxRegime.BOTH, '0'),
    )
    for code, regime, value in parameters:
        TaxRuleParameter.objects.create(
            rule_set=rule_set,
            code=code,
            description=code,
            regime=regime,
            numeric_value=Decimal(value),
            unit='Rupees',
            status=TaxRuleRowStatus.VERIFIED,
        )
    TaxDeductionRule.objects.create(
        rule_set=rule_set,
        code='SEC80C',
        name='Synthetic investment deduction',
        allowed_old=True,
        allowed_new=False,
        limit=Decimal('150000'),
        limit_type='Amount',
        status=TaxRuleRowStatus.VERIFIED,
    )
    return rule_set, actor


@pytest.mark.django_db
def test_template_sample_tax_and_rebate_marginal_relief():
    upload = _workbook_upload()
    payload, errors = validate_tax_workbook(upload)
    assert errors == []
    assert payload is not None

    new_tax = calculate_regime_tax(
        1_500_000,
        TaxRegime.NEW,
        TaxAgeGroup.BELOW_60,
        payload['slabs'],
        payload['parameters'],
        payload['surcharges'],
    )
    old_tax = calculate_regime_tax(
        1_500_000,
        TaxRegime.OLD,
        TaxAgeGroup.BELOW_60,
        payload['slabs'],
        payload['parameters'],
        payload['surcharges'],
    )
    at_rebate_limit = calculate_regime_tax(
        1_200_000,
        TaxRegime.NEW,
        TaxAgeGroup.BELOW_60,
        payload['slabs'],
        payload['parameters'],
        payload['surcharges'],
    )
    above_rebate_limit = calculate_regime_tax(
        1_201_000,
        TaxRegime.NEW,
        TaxAgeGroup.BELOW_60,
        payload['slabs'],
        payload['parameters'],
        payload['surcharges'],
    )
    assert new_tax['total_tax'] == Decimal('109200')
    assert old_tax['total_tax'] == Decimal('273000')
    assert at_rebate_limit['total_tax'] == 0
    assert above_rebate_limit['marginal_relief'] > 0
    assert above_rebate_limit['total_tax'] == Decimal('1040')


@pytest.mark.django_db
def test_import_gap_is_recorded_but_creates_no_rules(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        actor = _actor()
        upload = _workbook_upload(gap=True)
        payload, errors = validate_tax_workbook(upload)

        assert payload is None
        assert any('gaps or overlaps' in error for error in errors)
        record = record_tax_import(upload, actor, payload, errors)

        assert record.status == TaxRuleImport.Status.INVALID
        assert record.file.storage.exists(record.file.name)
        assert TaxRuleSet.objects.count() == 0
        assert AuditLog.objects.filter(action='taxrules.imported').exists()


@pytest.mark.django_db
def test_blank_template_download_preserves_template_sheets_and_headings():
    response = blank_template_response()
    workbook = load_workbook(BytesIO(response.content), data_only=True)

    assert 'Rule Set' in workbook.sheetnames
    assert 'Slabs New' in workbook.sheetnames
    assert 'Test Tax' in workbook.sheetnames
    assert workbook['Slabs New'].cell(1, 1).value == 'From (rupees)'
    assert workbook['Slabs New'].cell(2, 1).value is None
    workbook.close()


@pytest.mark.django_db
def test_activation_refuses_rows_to_verify(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        actor = _actor()
        record = _record_upload(_workbook_upload(verified=False), actor)

        with pytest.raises(ValidationError, match='every rule row'):
            activate_import(record, actor)

        assert TaxRuleSet.objects.count() == 0
        assert record.status == TaxRuleImport.Status.PREVIEWED


@pytest.mark.django_db
def test_activation_verification_setting_can_be_switched_off(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        actor = _actor()
        TaxRuleConfiguration.objects.create(
            pk=1,
            require_verified_activation=False,
        )
        record = _record_upload(_workbook_upload(verified=False), actor)

        rule_set = activate_import(record, actor)

        assert rule_set.active
        assert not rule_set.is_verified


@pytest.mark.django_db
def test_activation_versions_rules_and_rollback_restores_previous(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        actor = _actor()
        first = activate_import(
            _record_upload(_workbook_upload(verified=True), actor),
            actor,
        )
        second = activate_import(
            _record_upload(
                _workbook_upload(
                    verified=True,
                    source='Synthetic updated source',
                    effective_from=date(2026, 10, 1),
                ),
                actor,
            ),
            actor,
        )

        assert first.version == 1
        assert second.version == 2
        assert TaxRuleSet.objects.get(pk=first.pk).active
        assert TaxRuleSet.objects.get(pk=second.pk).active
        assert active_rule_set_for_tax_year(
            first.tax_year,
            date(2026, 9, 1),
        ).pk == first.pk
        assert active_rule_set_for_tax_year(
            first.tax_year,
            date(2026, 10, 1),
        ).pk == second.pk

        restored = rollback_tax_rule_set(second, actor)

        assert restored.pk == first.pk
        assert TaxRuleSet.objects.get(pk=first.pk).active
        assert not TaxRuleSet.objects.get(pk=second.pk).active
        assert active_rule_set_for_tax_year(
            first.tax_year,
            date(2026, 10, 1),
        ).pk == first.pk
        assert AuditLog.objects.filter(action='taxrules.rolled_back').exists()


@pytest.mark.django_db
def test_missing_declaration_blocks_monthly_tds():
    year = TaxYear.objects.create(
        name='Synthetic TY 2026-27',
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    rule_set, actor = _create_active_test_rules(year)
    employee = _employee()
    current_month = SalaryMonth.objects.create(month=date(2026, 5, 1))

    with pytest.raises(ValidationError, match='No Income Tax declaration'):
        build_monthly_tds_line(
            employee,
            current_month,
            'ROUND_HALF_UP',
        )


@pytest.mark.django_db
def test_monthly_tds_uses_projection_and_recalculates_from_locked_months():
    year = TaxYear.objects.create(
        name='Synthetic TY 2026-27',
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    rule_set, actor = _create_active_test_rules(year)
    employee = _employee()
    EmployeeTaxDeclaration.objects.create(
        employee=employee,
        tax_year=year,
        chosen_regime=EmployeeTaxDeclaration.Regime.NEW,
        age_group=TaxAgeGroup.BELOW_60,
    )
    april = SalaryMonth.objects.create(month=date(2026, 4, 1))
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.CREDIT,
        head_name='Basic Pay',
        amount=10_000,
        taxable=True,
    )
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.CREDIT,
        head_name='DA',
        amount=1_000,
        taxable=True,
    )
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.DEBIT,
        head_name='Income Tax TDS',
        amount=1_000,
    )
    april.status = SalaryMonth.Status.LOCKED
    april.locked_by = actor
    april.locked_at = timezone.now()
    april.save()

    may = SalaryMonth.objects.create(month=date(2026, 5, 1))
    may_tds = build_monthly_tds_line(employee, may, 'ROUND_HALF_UP')
    assert may_tds.amount == 1_855
    assert may_tds.calculation_snapshot['remaining_months'] == 11
    assert may_tds.calculation_snapshot['tax_already_deducted'] == '1000'

    SalaryLine.objects.create(
        employee=employee,
        salary_month=may,
        side=SalaryLine.Side.CREDIT,
        head_name='Basic Pay',
        amount=20_000,
        taxable=True,
    )
    SalaryLine.objects.create(
        employee=employee,
        salary_month=may,
        side=SalaryLine.Side.CREDIT,
        head_name='DA',
        amount=2_000,
        taxable=True,
    )
    may_tds.salary_month = may
    may_tds.amount = 1_855
    may_tds.save()
    may.status = SalaryMonth.Status.LOCKED
    may.locked_by = actor
    may.locked_at = timezone.now()
    may.save()

    june = SalaryMonth.objects.create(month=date(2026, 6, 1))
    june_tds = build_monthly_tds_line(employee, june, 'ROUND_HALF_UP')

    assert june_tds.amount != may_tds.amount
    assert june_tds.calculation_snapshot['remaining_months'] == 10
    assert june_tds.calculation_snapshot['tax_already_deducted'] == '2855'
    assert june_tds.calculation_snapshot['tax_rule_set_id'] == rule_set.pk


@pytest.mark.django_db
@pytest.mark.parametrize('with_declaration', (True, False))
def test_salary_processing_adds_tds_or_blocks_employee(with_declaration):
    year = TaxYear.objects.create(
        name='Synthetic TY 2026-27',
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    _create_active_test_rules(year)
    actor = _actor()
    employee = _employee()
    _assign_payroll(employee)
    if with_declaration:
        EmployeeTaxDeclaration.objects.create(
            employee=employee,
            tax_year=year,
            chosen_regime=EmployeeTaxDeclaration.Regime.NEW,
            age_group=TaxAgeGroup.BELOW_60,
        )
    Module.objects.update_or_create(
        app_label='incometax',
        defaults={
            'name': 'Income Tax',
            'enabled': True,
            'depends_on': ['annual'],
            'sort_order': 90,
            'is_core': False,
        },
    )
    april = SalaryMonth.objects.create(month=date(2026, 4, 1))
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.CREDIT,
        head_name='Basic Pay',
        amount=10_000,
        taxable=True,
    )
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.CREDIT,
        head_name='DA',
        amount=1_000,
        taxable=True,
    )
    april.status = SalaryMonth.Status.LOCKED
    april.locked_by = actor
    april.locked_at = timezone.now()
    april.save()
    may = SalaryMonth.objects.create(month=date(2026, 5, 1))

    result = process_salary_month(may, actor)

    if with_declaration:
        assert result['processed_employee_count'] == 1
        line = SalaryLine.objects.get(
            employee=employee,
            salary_month=may,
            head_name='Income Tax TDS',
        )
        assert line.side == SalaryLine.Side.DEBIT
        assert line.amount > 0
        assert line.calculation_snapshot['incometax_tds'] is True
    else:
        assert result['processed_employee_count'] == 0
        assert any(
            'No Income Tax declaration exists' in issue['reason']
            for issue in result['issues']
        )
        assert not SalaryLine.objects.filter(
            employee=employee,
            salary_month=may,
            head_name='Income Tax TDS',
        ).exists()


@pytest.mark.django_db
def test_annual_summary_labels_locked_months_and_projection():
    employee = _employee()
    actor = _actor()
    april = SalaryMonth.objects.create(month=date(2026, 4, 1))
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.CREDIT,
        head_name='Basic Pay',
        amount=10_000,
        taxable=True,
    )
    april.status = SalaryMonth.Status.LOCKED
    april.locked_by = actor
    april.locked_at = timezone.now()
    april.save()

    summary = employee_annual_summary(
        employee,
        date(2026, 4, 1),
        today=date(2026, 6, 1),
    )

    assert summary['rows'][0]['status'] == 'Actual'
    assert summary['rows'][1]['status'] == 'Estimate'
    assert summary['rows'][1]['gross'] == 10_000
    assert summary['projected_gross'] == 120_000
    workbook = load_workbook(
        BytesIO(annual_grid_excel(employee, date(2026, 4, 1)).content),
        data_only=True,
    )
    sheet = workbook['Annual Grid']
    assert sheet.cell(4, 2).value == 'Actual'
    assert sheet.cell(5, 2).value == 'Estimate'
    workbook.close()


@pytest.mark.django_db
def test_tax_import_admin_requires_admin_or_officer_role():
    Module.objects.update_or_create(
        app_label='incometax',
        defaults={
            'name': 'Income Tax',
            'enabled': True,
            'depends_on': ['annual'],
            'sort_order': 90,
            'is_core': False,
        },
    )
    user = get_user_model().objects.create_user(
        username='synthetic-tax-staff',
        is_staff=True,
    )
    user.account_profile.must_change_password = False
    user.account_profile.save(update_fields=('must_change_password',))
    client = Client()
    client.force_login(user)

    url = '/admin/incometax/taxruleimport/upload/'
    assert client.get(url).status_code == 403

    officer_group, _created = Group.objects.get_or_create(name='Officer')
    user.groups.add(officer_group)
    assert client.get(url).status_code == 200


@pytest.mark.django_db
def test_employee_tax_statement_exports_pdf_and_excel():
    year = TaxYear.objects.create(
        name='Synthetic TY 2026-27',
        start_date=date(2026, 4, 1),
        end_date=date(2027, 3, 31),
    )
    _create_active_test_rules(year)
    employee = _employee()
    EmployeeTaxDeclaration.objects.create(
        employee=employee,
        tax_year=year,
        chosen_regime=EmployeeTaxDeclaration.Regime.NEW,
        age_group=TaxAgeGroup.BELOW_60,
    )
    actor = _actor()
    april = SalaryMonth.objects.create(month=date(2026, 4, 1))
    SalaryLine.objects.create(
        employee=employee,
        salary_month=april,
        side=SalaryLine.Side.CREDIT,
        head_name='Basic Pay',
        amount=10_000,
        taxable=True,
    )
    april.status = SalaryMonth.Status.LOCKED
    april.locked_by = actor
    april.locked_at = timezone.now()
    april.save()

    report = tax_year_report(employee, year)
    excel_response = tax_statement_excel(report)
    workbook = load_workbook(BytesIO(excel_response.content), data_only=True)
    assert workbook.sheetnames == [
        'Statement',
        'Month-wise Earnings',
        'Tax Deductions',
        'Monthly TDS',
        'Tax by Slab',
        'Certificate Summary',
    ]
    assert workbook['Statement']['B4'].value == employee.pan
    workbook.close()
    pdf_response = tax_statement_pdf(report)
    assert pdf_response.content.startswith(b'%PDF')
