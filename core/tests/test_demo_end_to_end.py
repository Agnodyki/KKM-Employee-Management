from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from annual.services import employee_annual_summary
from core.models import Module
from deductions.models import LoanAccount
from employee.models import Employee
from incometax.models import (
    EmployeeTaxDeclaration,
    TaxAgeGroup,
    TaxRegime,
    TaxRuleImport,
    TaxRuleParameter,
    TaxRuleRowStatus,
    TaxRuleSet,
    TaxSlab,
    TaxYear,
)
from incometax.services import employee_tax_computation
from leave.services import get_leave_balance
from salary.models import SalaryLine, SalaryMonth
from salary.services import (
    get_month_totals,
    lock_salary_month,
    process_salary_month,
)


@pytest.mark.django_db
def test_demo_payroll_three_months_matches_hand_calculation():
    call_command('seed_demo')
    Module.objects.filter(
        app_label__in=('deductions', 'dutyallowance', 'leave'),
    ).update(enabled=True)
    Module.objects.filter(app_label='incometax').update(enabled=False)

    actor = get_user_model().objects.get(username='DEMO-seed-actor')
    months = list(
        SalaryMonth.objects.filter(month__year=2099).order_by('month')
    )
    employees = Employee.objects.filter(is_demo=True)
    loan_employee = employees.get(employee_code='DEMO-008')
    lop_employee = employees.get(employee_code='DEMO-007')

    first_result = process_salary_month(months[0], actor)
    assert first_result['processed_employee_count'] == 12
    assert first_result['issues'] == []
    lock_salary_month(first_result['salary_month'], actor)

    rule_set, tax_year = _create_synthetic_tax_rules(actor)
    for employee in employees:
        EmployeeTaxDeclaration.objects.create(
            employee=employee,
            tax_year=tax_year,
            chosen_regime=TaxRegime.NEW,
            age_group=TaxAgeGroup.BELOW_60,
        )
    Module.objects.filter(app_label='incometax').update(enabled=True)

    results = []
    for month in months[1:]:
        result = process_salary_month(month, actor)
        assert result['processed_employee_count'] == 12
        assert result['issues'] == []
        results.append(result)
        lock_salary_month(result['salary_month'], actor)
    for month in months:
        month.refresh_from_db()

    april_totals = get_month_totals(months[0], loan_employee.pk)
    may_totals = get_month_totals(months[1], loan_employee.pk)
    june_totals = get_month_totals(months[2], loan_employee.pk)

    # Hand check: basic 12,000 + 10% synthetic DA (1,200) = 13,200 gross.
    # Annual projected income is 13,200 x 12 = 158,400. The invented test
    # slabs give 50,000 x 10% + 108,400 x 20% = 26,680 annual tax.
    # May TDS is 26,680 / 11 = 2,425.45 -> 2,425; June is
    # (26,680 - 2,425) / 10 = 2,425.50 -> 2,426 (half-up).
    assert april_totals == {'gross': 13_200, 'total_deductions': 600, 'net': 12_600}
    assert may_totals == {'gross': 13_200, 'total_deductions': 3_025, 'net': 10_175}
    assert june_totals == {'gross': 13_200, 'total_deductions': 3_026, 'net': 10_174}
    assert [
        SalaryLine.objects.get(
            employee=loan_employee,
            salary_month=month,
            head_name='Income Tax TDS',
        ).amount
        for month in months[1:]
    ] == [2_425, 2_426]

    loan = LoanAccount.objects.get(employee=loan_employee)
    assert loan.balance == 0
    assert get_leave_balance(
        lop_employee,
        'demo-leave',
        as_of=months[2].month,
    ) == Decimal('20')
    assert SalaryLine.objects.get(
        employee=lop_employee,
        salary_month=months[1],
        head_name='Loss of Pay',
    ).amount == 710

    summary = employee_annual_summary(
        loan_employee,
        tax_year.start_date,
        today=date(2099, 6, 30),
    )
    declaration = EmployeeTaxDeclaration.objects.get(
        employee=loan_employee,
        tax_year=tax_year,
    )
    computation = employee_tax_computation(rule_set, declaration, summary)
    assert summary['actual_tax_deducted'] == 4_851
    assert computation[TaxRegime.NEW]['gross_salary'] == Decimal('158400')
    assert computation[TaxRegime.NEW]['total_tax'] == Decimal('26680')


def _create_synthetic_tax_rules(actor):
    start = date(2099, 4, 1)
    tax_year = TaxYear.objects.create(
        name='DEMO TY 2099-2100',
        start_date=start,
        end_date=date(2100, 3, 31),
    )
    imported = TaxRuleImport.objects.create(
        file='tax_rules/imports/DEMO-synthetic-rules.xlsx',
        file_name='DEMO-synthetic-rules.xlsx',
        file_sha256='1' * 64,
        validated_data={},
        imported_by=actor,
        status=TaxRuleImport.Status.ACTIVATED,
    )
    rule_set = TaxRuleSet.objects.create(
        tax_year=tax_year,
        name='DEMO Synthetic Rules',
        version=1,
        effective_from=start,
        applicable_act='DEMO only',
        source='Invented rules for automated tests only',
        verified_on=start,
        verified_by='Synthetic test fixture',
        active=True,
        source_import=imported,
    )
    for regime, age_group in (
        (TaxRegime.NEW, ''),
        (TaxRegime.OLD, TaxAgeGroup.BELOW_60),
        (TaxRegime.OLD, TaxAgeGroup.AGE_60_TO_79),
        (TaxRegime.OLD, TaxAgeGroup.AGE_80_AND_ABOVE),
    ):
        for from_amount, to_amount, rate in (
            (0, 50_000, Decimal('0.1')),
            (50_000, None, Decimal('0.2')),
        ):
            TaxSlab.objects.create(
                rule_set=rule_set,
                regime=regime,
                age_group=age_group,
                from_amount=from_amount,
                to_amount=to_amount,
                rate=rate,
                status=TaxRuleRowStatus.VERIFIED,
            )
    for code, regime in (
        ('STD_DED_NEW', TaxRegime.NEW),
        ('STD_DED_OLD', TaxRegime.OLD),
        ('REBATE_LIMIT_NEW', TaxRegime.NEW),
        ('REBATE_MAX_NEW', TaxRegime.NEW),
        ('REBATE_LIMIT_OLD', TaxRegime.OLD),
        ('REBATE_MAX_OLD', TaxRegime.OLD),
        ('CESS_RATE', TaxRegime.BOTH),
    ):
        TaxRuleParameter.objects.create(
            rule_set=rule_set,
            code=code,
            description=f'DEMO {code}',
            regime=regime,
            numeric_value=Decimal('0'),
            unit='Rupees or fraction, synthetic test only',
            status=TaxRuleRowStatus.VERIFIED,
        )
    return rule_set, tax_year
