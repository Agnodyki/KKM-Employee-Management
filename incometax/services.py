from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from annual.services import employee_annual_summary
from core.models import AuditLog
from salary.models import SalaryLine, SalaryMonth

from .models import (
    DeclaredTaxDeduction,
    EmployeeTaxDeclaration,
    TaxDeductionRule,
    TaxRegime,
    TaxRuleConfiguration,
    TaxRuleImport,
    TaxRuleParameter,
    TaxRuleRowStatus,
    TaxRuleSet,
    TaxSlab,
    TaxSurcharge,
    TaxForm,
    TaxYear,
)


def _value(row, key):
    if isinstance(row, dict):
        return row.get(key)
    return getattr(row, key)


def _decimal(value, label):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError(f'{label} is missing or invalid.') from exc
    if not result.is_finite():
        raise ValidationError(f'{label} is missing or invalid.')
    return result


def _parameter_value(parameters, code, regime):
    matching = [
        row for row in parameters
        if _value(row, 'code') == code
        and _value(row, 'regime') in (regime, TaxRegime.BOTH)
    ]
    if len(matching) != 1 or _value(matching[0], 'numeric_value') is None:
        raise ValidationError(f'Tax parameter {code} is missing for this regime.')
    return _decimal(_value(matching[0], 'numeric_value'), code)


def _slabs_for_regime(slabs, regime, age_group):
    rows = [
        row for row in slabs
        if _value(row, 'regime') == regime
        and (
            _value(row, 'age_group') == age_group
            if regime == TaxRegime.OLD
            else not _value(row, 'age_group')
        )
    ]
    rows.sort(key=lambda row: _value(row, 'from_amount'))
    if not rows:
        raise ValidationError(f'No {regime} tax slabs are configured.')
    return rows


def _tax_from_slabs(income, slabs):
    tax = Decimal('0')
    details = []
    for slab in slabs:
        lower = Decimal(_value(slab, 'from_amount'))
        upper_value = _value(slab, 'to_amount')
        upper = Decimal(upper_value) if upper_value is not None else income
        taxable_band = max(Decimal('0'), min(income, upper) - lower)
        rate = _decimal(_value(slab, 'rate'), 'Tax slab rate')
        band_tax = taxable_band * rate
        tax += band_tax
        details.append({
            'from_amount': int(lower),
            'to_amount': int(upper_value) if upper_value is not None else None,
            'rate': rate,
            'taxable_amount': taxable_band,
            'tax': band_tax,
        })
    return tax, details


def _rebate_adjusted_tax(income, regime, slabs, parameters):
    tax, details = _tax_from_slabs(income, slabs)
    suffix = 'NEW' if regime == TaxRegime.NEW else 'OLD'
    limit = _parameter_value(
        parameters,
        f'REBATE_LIMIT_{suffix}',
        regime,
    )
    maximum = _parameter_value(
        parameters,
        f'REBATE_MAX_{suffix}',
        regime,
    )
    rebate = Decimal('0')
    marginal_relief = Decimal('0')
    if income <= limit:
        rebate = min(tax, maximum)
    elif regime == TaxRegime.NEW:
        threshold_tax, _details = _tax_from_slabs(limit, slabs)
        threshold_tax = max(
            Decimal('0'),
            threshold_tax - min(threshold_tax, maximum),
        )
        marginal_relief = min(
            tax,
            max(
                Decimal('0'),
                tax - threshold_tax - (income - limit),
            ),
        )
    after_rebate = max(Decimal('0'), tax - rebate - marginal_relief)
    return {
        'tax_by_slab': details,
        'tax_before_rebate': tax,
        'rebate': rebate,
        'marginal_relief': marginal_relief,
        'tax_after_rebate': after_rebate,
        'rebate_limit': limit,
        'maximum_rebate': maximum,
    }


def _surcharge_adjusted_tax(income, regime, slabs, parameters, surcharges, tax_data):
    rows = [
        row for row in surcharges
        if _value(row, 'regime') == regime
    ]
    applicable = [
        row for row in rows
        if income > Decimal(_value(row, 'income_above'))
    ]
    selected = max(
        applicable,
        key=lambda row: _value(row, 'income_above'),
        default=None,
    )
    rate = (
        _decimal(_value(selected, 'rate'), 'Surcharge rate')
        if selected
        else Decimal('0')
    )
    before_relief = tax_data['tax_after_rebate'] * (Decimal('1') + rate)
    relief = Decimal('0')
    if selected:
        threshold = Decimal(_value(selected, 'income_above'))
        lower_rate_rows = [
            row for row in rows
            if Decimal(_value(row, 'income_above')) < threshold
        ]
        previous_rate_row = max(
            lower_rate_rows,
            key=lambda row: _value(row, 'income_above'),
            default=None,
        )
        previous_rate = (
            _decimal(_value(previous_rate_row, 'rate'), 'Surcharge rate')
            if previous_rate_row
            else Decimal('0')
        )
        threshold_tax = _rebate_adjusted_tax(
            threshold,
            regime,
            slabs,
            parameters,
        )['tax_after_rebate']
        allowed_total = (
            threshold_tax * (Decimal('1') + previous_rate)
            + income
            - threshold
        )
        relief = max(Decimal('0'), before_relief - allowed_total)
    after_relief = max(Decimal('0'), before_relief - relief)
    return {
        'surcharge_rate': rate,
        'surcharge_marginal_relief': relief,
        'surcharge': max(Decimal('0'), after_relief - tax_data['tax_after_rebate']),
        'tax_and_surcharge': after_relief,
    }


def calculate_regime_tax(
    taxable_income,
    regime,
    age_group,
    slabs,
    parameters,
    surcharges,
):
    income = _decimal(taxable_income, 'Taxable income')
    if income < 0:
        raise ValidationError('Taxable income cannot be negative.')
    regime_slabs = _slabs_for_regime(slabs, regime, age_group)
    tax_data = _rebate_adjusted_tax(income, regime, regime_slabs, parameters)
    surcharge_data = _surcharge_adjusted_tax(
        income,
        regime,
        regime_slabs,
        parameters,
        surcharges,
        tax_data,
    )
    cess_rate = _parameter_value(parameters, 'CESS_RATE', regime)
    cess = surcharge_data['tax_and_surcharge'] * cess_rate
    return {
        **tax_data,
        **surcharge_data,
        'regime': regime,
        'age_group': age_group,
        'taxable_income': income,
        'cess_rate': cess_rate,
        'cess': cess,
        'total_tax': surcharge_data['tax_and_surcharge'] + cess,
    }


def calculate_rule_set_tax(rule_set, taxable_income, regime, age_group):
    if not rule_set.is_verified:
        raise ValidationError(
            'The active tax rule set is not verified; no tax was calculated.'
        )
    return calculate_regime_tax(
        taxable_income,
        regime,
        age_group,
        list(rule_set.slabs.all()),
        list(rule_set.parameters.all()),
        list(rule_set.surcharges.all()),
    )


def _annual_income_parts(summary):
    gross = Decimal('0')
    exempt = Decimal('0')
    basic_plus_da = Decimal('0')
    employer_nps = Decimal('0')
    actual_hra = Decimal('0')
    for row in summary['rows']:
        for column, amount in zip(summary['head_columns'], row['column_values']):
            side, head_name, taxable = column['key']
            value = Decimal(amount)
            if side == SalaryLine.Side.CREDIT:
                if taxable == 'Not classified':
                    raise ValidationError(
                        f'Salary head "{head_name}" has no taxable/exempt status; '
                        'classify it before calculating tax.'
                    )
                gross += value
                if taxable == 'Exempt':
                    exempt += value
                if head_name.casefold() in {'basic pay', 'da'}:
                    basic_plus_da += value
                if 'hra' in head_name.casefold():
                    actual_hra += value
            elif side == SalaryLine.Side.EMPLOYER and 'nps' in head_name.casefold():
                employer_nps += value
    return {
        'gross_salary': gross,
        'exempt_allowances': exempt,
        'basic_plus_da': basic_plus_da,
        'employer_nps': employer_nps,
        'actual_hra': actual_hra,
    }


def _declaration_deductions(declaration, rule_set, regime, income_parts):
    rules = {
        row.code: row
        for row in rule_set.deductions.all()
    }
    declarations = {
        row.code: row
        for row in declaration.declared_deductions.all()
    }
    unknown_codes = sorted(set(declarations) - set(rules))
    if unknown_codes:
        raise ValidationError(
            'These declared deduction codes are missing from the active rules: '
            + ', '.join(unknown_codes)
        )
    applied = []
    total = Decimal('0')
    for code, rule in rules.items():
        is_allowed = (
            rule.allowed_new if regime == TaxRegime.NEW else rule.allowed_old
        )
        if not is_allowed:
            continue
        if code == 'SEC80CCD2':
            amount = income_parts['employer_nps']
            if amount <= 0:
                continue
            if not declaration.employer_nps_category:
                raise ValidationError(
                    'Select the employer NPS category before claiming this deduction.'
                )
            parameter_code = (
                'NPS_EMPLOYER_PCT_GOVT'
                if declaration.employer_nps_category
                == declaration.EmployerNPSCategory.GOVERNMENT
                else 'NPS_EMPLOYER_PCT_OTHER'
            )
            rate = _parameter_value(
                list(rule_set.parameters.all()),
                parameter_code,
                regime,
            )
            amount = min(amount, income_parts['basic_plus_da'] * rate)
        else:
            declared = declarations.get(code)
            if declared is None:
                continue
            amount = Decimal(declared.amount)
            if rule.limit is not None and rule.limit_type.casefold() == 'amount':
                amount = min(amount, rule.limit)
            if code == 'HRA_EXEMPT':
                if declaration.rent_paid is None or declaration.rent_paid <= 0:
                    raise ValidationError(
                        'Enter rent paid before claiming an HRA exemption.'
                    )
                amount = min(amount, income_parts['actual_hra'])
        if amount > 0:
            total += amount
            applied.append({
                'code': code,
                'name': rule.name,
                'declared_amount': (
                    declarations[code].amount if code in declarations else None
                ),
                'allowed_amount': amount,
                'section_earlier_act': rule.section_earlier_act,
                'section_2025_act': rule.section_2025_act,
            })
    return total, applied


def employee_tax_computation(rule_set, declaration, annual_summary):
    if not rule_set.is_verified:
        raise ValidationError(
            'The active tax rule set is not verified; no tax was calculated.'
        )
    income_parts = _annual_income_parts(annual_summary)
    other_income = Decimal(declaration.other_income)
    computations = {}
    for regime in (TaxRegime.NEW, TaxRegime.OLD):
        suffix = 'NEW' if regime == TaxRegime.NEW else 'OLD'
        standard_deduction = _parameter_value(
            list(rule_set.parameters.all()),
            f'STD_DED_{suffix}',
            regime,
        )
        deductions, applied_deductions = _declaration_deductions(
            declaration,
            rule_set,
            regime,
            income_parts,
        )
        salary_income = max(
            Decimal('0'),
            income_parts['gross_salary']
            - income_parts['exempt_allowances']
            - standard_deduction,
        )
        taxable_income = max(
            Decimal('0'),
            salary_income + other_income - deductions,
        )
        tax = calculate_regime_tax(
            taxable_income,
            regime,
            declaration.age_group,
            list(rule_set.slabs.all()),
            list(rule_set.parameters.all()),
            list(rule_set.surcharges.all()),
        )
        computations[regime] = {
            **tax,
            'gross_salary': income_parts['gross_salary'],
            'exempt_allowances': income_parts['exempt_allowances'],
            'standard_deduction': standard_deduction,
            'salary_income': salary_income,
            'other_income': other_income,
            'deductions_allowed': deductions,
            'applied_deductions': applied_deductions,
        }
    computations['saving_new'] = (
        computations[TaxRegime.OLD]['total_tax']
        - computations[TaxRegime.NEW]['total_tax']
    )
    computations['income_parts'] = income_parts
    return computations


def active_rule_set_for_tax_year(tax_year, as_of):
    return (
        TaxRuleSet.objects.filter(
            tax_year=tax_year,
            active=True,
            effective_from__lte=as_of,
        )
        .order_by('-effective_from', '-version')
        .first()
    )


def _active_rule_set(salary_month):
    tax_year = TaxYear.objects.filter(
        start_date__lte=salary_month.month,
        end_date__gte=salary_month.month,
    ).first()
    if tax_year is None:
        raise ValidationError(
            'No Income Tax rule set is configured for this salary month.'
        )
    rule_set = active_rule_set_for_tax_year(tax_year, salary_month.month)
    if rule_set is None:
        raise ValidationError(
            'There is no active Income Tax rule set effective for this month.'
        )
    if not rule_set.is_verified:
        raise ValidationError(
            'The active Income Tax rule set has unverified rows; no TDS was calculated.'
        )
    return rule_set


def build_monthly_tds_line(employee, salary_month, rounding_rule):
    from salary.services import round_to_rupee

    rule_set = _active_rule_set(salary_month)
    declaration = EmployeeTaxDeclaration.objects.filter(
        employee=employee,
        tax_year=rule_set.tax_year,
    ).prefetch_related('declared_deductions').first()
    if declaration is None:
        raise ValidationError(
            f'No Income Tax declaration exists for {employee.employee_code} '
            f'and {rule_set.tax_year.name}; no TDS was calculated.'
        )
    summary = employee_annual_summary(
        employee,
        rule_set.tax_year.start_date,
        today=salary_month.month,
    )
    if not summary['latest_locked_month']:
        raise ValidationError(
            'No locked salary month is available to estimate annual income; '
            'no TDS was calculated.'
        )
    computation = employee_tax_computation(rule_set, declaration, summary)
    regime_tax = computation[declaration.chosen_regime]['total_tax']
    already_deducted = sum(
        row['tax_deducted']
        for row in summary['rows']
        if row['status'] == 'Actual' and row['month'] < salary_month.month
    )
    already_deducted = Decimal(already_deducted)
    remaining_months = (
        (rule_set.tax_year.end_date.year - salary_month.month.year) * 12
        + rule_set.tax_year.end_date.month
        - salary_month.month.month
        + 1
    )
    if remaining_months <= 0:
        raise ValidationError('There are no salary months remaining in this tax year.')
    monthly_due = max(
        Decimal('0'),
        (regime_tax - Decimal(already_deducted)) / Decimal(remaining_months),
    )
    amount = round_to_rupee(monthly_due, rounding_rule)
    if amount <= 0:
        return None
    return SalaryLine(
        employee=employee,
        salary_month=salary_month,
        side=SalaryLine.Side.DEBIT,
        head_name='Income Tax TDS',
        head_order=90,
        amount=amount,
        rate_label='Estimated annual balance divided by remaining months',
        calculation_snapshot={
            'incometax_tds': True,
            'tax_rule_set_id': rule_set.pk,
            'tax_rule_set_name': rule_set.name,
            'tax_rule_set_version': rule_set.version,
            'tax_rule_source': rule_set.source,
            'tax_rule_verified_on': (
                rule_set.verified_on.isoformat() if rule_set.verified_on else ''
            ),
            'chosen_regime': declaration.chosen_regime,
            'estimated_annual_tax': str(regime_tax),
            'estimated_new_regime_tax': str(
                computation[TaxRegime.NEW]['total_tax']
            ),
            'estimated_old_regime_tax': str(
                computation[TaxRegime.OLD]['total_tax']
            ),
            'tax_already_deducted': str(already_deducted),
            'remaining_months': remaining_months,
            'rounding_rule': rounding_rule,
        },
    )


def tax_year_report(employee, tax_year, rule_set=None):
    as_of = min(timezone.localdate(), tax_year.end_date)
    rule_set = rule_set or active_rule_set_for_tax_year(tax_year, as_of)
    if rule_set is None:
        raise ValidationError(f'No active tax rule set exists for {tax_year.name}.')
    if not rule_set.is_verified:
        raise ValidationError(
            'The active tax rule set is not verified; no tax statement is available.'
        )
    declaration = EmployeeTaxDeclaration.objects.filter(
        employee=employee,
        tax_year=tax_year,
    ).prefetch_related('declared_deductions').first()
    if declaration is None:
        raise ValidationError(
            f'No Income Tax declaration exists for {employee.employee_code} '
            f'and {tax_year.name}.'
        )
    annual_summary = employee_annual_summary(employee, tax_year.start_date)
    computation = employee_tax_computation(rule_set, declaration, annual_summary)
    actual_tds = sum(
        row['tax_deducted']
        for row in annual_summary['rows']
        if row['status'] == 'Actual'
    )
    chosen_tax = computation[declaration.chosen_regime]['total_tax']
    return {
        'employee': employee,
        'tax_year': tax_year,
        'rule_set': rule_set,
        'declaration': declaration,
        'annual_summary': annual_summary,
        'computation': computation,
        'actual_tds': actual_tds,
        'balance': chosen_tax - Decimal(actual_tds),
        'institution_tan': (
            TaxRuleConfiguration.objects.filter(pk=1)
            .values_list('institution_tan', flat=True)
            .first()
            or ''
        ),
    }


@transaction.atomic
def activate_import(import_record, actor):
    record = TaxRuleImport.objects.select_for_update().get(pk=import_record.pk)
    if record.status != TaxRuleImport.Status.PREVIEWED:
        raise ValidationError(
            'Only a valid, unactivated import preview can be activated.'
        )
    payload = record.validated_data
    configuration = TaxRuleConfiguration.objects.filter(pk=1).first()
    require_verified = (
        configuration.require_verified_activation
        if configuration
        else True
    )
    rows = (
        payload['slabs']
        + payload['parameters']
        + payload['surcharges']
        + payload['deductions']
        + payload['forms']
    )
    all_verified = all(
        row['status'] == TaxRuleRowStatus.VERIFIED
        for row in rows
    )
    rule_values = payload['rule_set']
    if require_verified and not all_verified:
        raise ValidationError(
            'Activation refused: every rule row must have Status Verified.'
        )
    if require_verified and (
        not rule_values['verified_on']
        or not rule_values['verified_by'].strip()
    ):
        raise ValidationError(
            'Activation requires Verified on and Verified by.'
        )
    if require_verified and (
        not rule_values['verified_on']
        or not rule_values['verified_by'].strip()
    ):
        raise ValidationError(
            'Activation requires Verified on and Verified by.'
        )

    start = date.fromisoformat(rule_values['start_date'])
    end = date.fromisoformat(rule_values['end_date'])
    tax_year, _created = TaxYear.objects.get_or_create(
        start_date=start,
        defaults={'name': rule_values['name'], 'end_date': end},
    )
    if tax_year.name != rule_values['name'] or tax_year.end_date != end:
        tax_year.name = rule_values['name']
        tax_year.end_date = end
        tax_year.full_clean()
        tax_year.save(update_fields=('name', 'end_date'))
    version = (
        TaxRuleSet.objects.filter(tax_year=tax_year)
        .aggregate(maximum=Max('version'))['maximum']
        or 0
    ) + 1
    rule_set = TaxRuleSet(
        tax_year=tax_year,
        name=rule_values['name'],
        version=version,
        effective_from=date.fromisoformat(rule_values['effective_from']),
        applicable_act=rule_values['applicable_act'],
        source=rule_values['source'],
        verified_on=date.fromisoformat(rule_values['verified_on'])
        if rule_values['verified_on']
        else None,
        verified_by=rule_values['verified_by'],
        remarks=rule_values['remarks'],
        active=False,
        source_import=record,
    )
    rule_set.full_clean()
    rule_set.save()

    for row in payload['slabs']:
        TaxSlab.objects.create(
            rule_set=rule_set,
            regime=row['regime'],
            age_group=row['age_group'],
            from_amount=row['from_amount'],
            to_amount=row['to_amount'],
            rate=Decimal(row['rate']),
            status=row['status'],
            source_notes=row['source_notes'],
        )
    for row in payload['parameters']:
        TaxRuleParameter.objects.create(
            rule_set=rule_set,
            code=row['code'],
            description=row['description'],
            regime=row['regime'],
            numeric_value=Decimal(row['numeric_value'])
            if row['numeric_value']
            else None,
            text_value=row['text_value'],
            unit=row['unit'],
            status=row['status'],
            source_notes=row['source_notes'],
        )
    for row in payload['surcharges']:
        TaxSurcharge.objects.create(
            rule_set=rule_set,
            regime=row['regime'],
            income_above=row['income_above'],
            rate=Decimal(row['rate']),
            status=row['status'],
            source_notes=row['source_notes'],
        )
    for row in payload['deductions']:
        TaxDeductionRule.objects.create(
            rule_set=rule_set,
            code=row['code'],
            name=row['name'],
            section_earlier_act=row['section_earlier_act'],
            section_2025_act=row['section_2025_act'],
            allowed_old=row['allowed_old'],
            allowed_new=row['allowed_new'],
            limit=Decimal(row['limit']) if row['limit'] else None,
            limit_type=row['limit_type'],
            status=row['status'],
            notes=row['notes'],
        )
    for row in payload['forms']:
        TaxForm.objects.create(
            rule_set=rule_set,
            purpose=row['purpose'],
            earlier_name=row['earlier_name'],
            current_name=row['current_name'],
            applies_from=date.fromisoformat(row['applies_from']),
            status=row['status'],
            notes=row['notes'],
        )

    TaxRuleSet.objects.filter(pk=rule_set.pk).update(active=True)
    record.status = TaxRuleImport.Status.ACTIVATED
    record.activation_error = ''
    record.save(update_fields=('status', 'activation_error'))
    AuditLog.objects.create(
        actor=actor,
        action='taxrules.activated',
        app_label='incometax',
        object_id=str(rule_set.pk),
        details={
            'tax_year': tax_year.name,
            'version': version,
            'source_import_id': record.pk,
            'file_name': record.file_name,
        },
    )
    rule_set.refresh_from_db()
    return rule_set


@transaction.atomic
def rollback_tax_rule_set(rule_set, actor):
    current = TaxRuleSet.objects.select_for_update().get(pk=rule_set.pk)
    latest_active = (
        TaxRuleSet.objects.filter(tax_year=current.tax_year, active=True)
        .order_by('-version')
        .first()
    )
    if latest_active is None or latest_active.pk != current.pk:
        raise ValidationError('Only the latest active rule set can be rolled back.')
    previous = (
        TaxRuleSet.objects.filter(
            tax_year=current.tax_year,
            version__lt=current.version,
        )
        .order_by('-version')
        .first()
    )
    if previous is None:
        raise ValidationError('There is no previous rule set to restore.')
    configuration = TaxRuleConfiguration.objects.filter(pk=1).first()
    require_verified = (
        configuration.require_verified_activation
        if configuration
        else True
    )
    if require_verified and not previous.is_verified:
        raise ValidationError(
            'The previous rule set is not verified and cannot be activated.'
        )
    TaxRuleSet.objects.filter(pk=current.pk).update(active=False)
    TaxRuleSet.objects.filter(pk=previous.pk).update(active=True)
    AuditLog.objects.create(
        actor=actor,
        action='taxrules.rolled_back',
        app_label='incometax',
        object_id=str(previous.pk),
        details={
            'tax_year': current.tax_year.name,
            'deactivated_version': current.version,
            'restored_version': previous.version,
        },
    )
    return previous
