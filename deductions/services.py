from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from core.models import AuditLog
from salary.models import SalaryLine

from .models import DeductionType, EmployeeDeduction, LoanAccount, LoanRecovery


PERCENTAGE_TYPES = {
    DeductionType.CalculationType.PERCENTAGE_BASIC,
    DeductionType.CalculationType.PERCENTAGE_BASIC_DA,
}


def _effective_type(enrolment, salary_month):
    deduction_type = (
        DeductionType.objects.filter(
            code=enrolment.deduction_type.code,
            effective_from__lte=salary_month,
        )
        .order_by('-effective_from', '-pk')
        .first()
    )
    if deduction_type is None and (
        enrolment.amount_override is not None
        or (
            enrolment.percentage_override is not None
            and enrolment.deduction_type.calculation_type in PERCENTAGE_TYPES
        )
    ):
        return enrolment.deduction_type
    return deduction_type


def _basis_for(calculation_type, basic_pay, da_amount):
    if calculation_type == DeductionType.CalculationType.PERCENTAGE_BASIC:
        return basic_pay, 'basic'
    if calculation_type == DeductionType.CalculationType.PERCENTAGE_BASIC_DA:
        return basic_pay + da_amount, 'basic_plus_da'
    return None, None


def _slab_amount(deduction_type, base_amount):
    for band in deduction_type.slab_rates:
        if (
            base_amount >= band['minimum']
            and (band['maximum'] is None or base_amount <= band['maximum'])
        ):
            return band['amount']
    raise ValidationError(
        f'No approved slab for {deduction_type.name} covers the employee pay.'
    )


def _unique_head_name(base_name, used_names):
    count = used_names.get(base_name, 0) + 1
    used_names[base_name] = count
    return base_name if count == 1 else f'{base_name} ({count})'


def _calculate_enrolment(
    enrolment,
    deduction_type,
    basic_pay,
    da_amount,
    gross_credits,
    rounding_rule,
):
    from salary.services import round_to_rupee

    if deduction_type.rate_status != DeductionType.RateStatus.CONFIRMED:
        if enrolment.amount_override is None and enrolment.percentage_override is None:
            raise ValidationError(
                f'{deduction_type.name}: the rate is to be confirmed.'
            )
    if not deduction_type.active:
        raise ValidationError(
            f'{deduction_type.name}: the deduction type is inactive.'
        )
    if (
        deduction_type.applicable_category not in (
            DeductionType.Category.ALL,
            enrolment.employee.category.code,
        )
    ):
        raise ValidationError(
            f'{deduction_type.name}: it does not apply to this employee category.'
        )

    calculation_type = deduction_type.calculation_type
    if enrolment.amount_override is not None:
        amount = enrolment.amount_override
        used_rate = Decimal(amount)
        rate_label = 'Employee amount override'
        calculation_base = None
    elif calculation_type == DeductionType.CalculationType.FIXED:
        if deduction_type.rate is None:
            raise ValidationError(f'{deduction_type.name}: fixed amount is missing.')
        amount = round_to_rupee(deduction_type.rate, rounding_rule)
        used_rate = deduction_type.rate
        rate_label = 'Fixed amount'
        calculation_base = None
    elif calculation_type in PERCENTAGE_TYPES:
        percentage = enrolment.percentage_override
        if percentage is None:
            if deduction_type.rate_status != DeductionType.RateStatus.CONFIRMED:
                raise ValidationError(
                    f'{deduction_type.name}: the percentage rate is to be confirmed.'
                )
            percentage = deduction_type.rate
        if percentage is None:
            raise ValidationError(f'{deduction_type.name}: percentage rate is missing.')
        calculation_base, base_label = _basis_for(
            calculation_type,
            basic_pay,
            da_amount,
        )
        amount = round_to_rupee(
            Decimal(calculation_base) * percentage / Decimal('100'),
            rounding_rule,
        )
        used_rate = percentage
        rate_label = f'{base_label} percentage'
    elif calculation_type == DeductionType.CalculationType.SLAB:
        if deduction_type.rate_status != DeductionType.RateStatus.CONFIRMED:
            raise ValidationError(
                f'{deduction_type.name}: the slab rate is to be confirmed.'
            )
        slab_bases = {
            DeductionType.SlabBasis.BASIC: basic_pay,
            DeductionType.SlabBasis.BASIC_PLUS_DA: basic_pay + da_amount,
            DeductionType.SlabBasis.GROSS_CREDITS: gross_credits,
        }
        calculation_base = slab_bases.get(deduction_type.slab_basis)
        if calculation_base is None:
            raise ValidationError(
                f'{deduction_type.name}: select an approved slab calculation basis.'
            )
        amount = _slab_amount(deduction_type, calculation_base)
        used_rate = Decimal(amount)
        rate_label = 'Slab amount on basic plus DA'
    else:
        raise ValidationError(
            f'{deduction_type.name}: select and confirm its calculation type.'
        )

    snapshot = {
        'deduction_type_code': deduction_type.code,
        'deduction_type_name': deduction_type.name,
        'deduction_type_effective_from': (
            deduction_type.effective_from.isoformat()
            if deduction_type.effective_from
            else None
        ),
        'order_reference': deduction_type.order_reference,
        'calculation_type': calculation_type,
        'slab_basis': deduction_type.slab_basis,
        'rate_status': deduction_type.rate_status,
        'used_rate_or_amount': str(used_rate),
        'rate_label': rate_label,
        'calculation_base': calculation_base,
        'amount_override': enrolment.amount_override,
        'percentage_override': (
            str(enrolment.percentage_override)
            if enrolment.percentage_override is not None
            else None
        ),
        'rounding_rule': rounding_rule,
        'order_of_deduction': deduction_type.order_of_deduction,
        'employee_deduction_id': enrolment.pk,
    }
    return amount, used_rate, rate_label, snapshot


def build_employee_deduction_lines(
    *,
    employee,
    salary_month,
    basic_pay,
    da_amount,
    gross_credits,
    rounding_rule,
):
    from salary.services import round_to_rupee

    month = salary_month.month
    enrolments = EmployeeDeduction.objects.filter(
        employee=employee,
        status=EmployeeDeduction.Status.ACTIVE,
        start_month__lte=month,
    ).filter(
        Q(end_month__isnull=True) | Q(end_month__gte=month)
    ).select_related(
        'employee__category',
        'deduction_type',
    ).order_by(
        'deduction_type__order_of_deduction',
        'deduction_type__code',
        'pk',
    )

    lines = []
    loan_recoveries = []
    used_names = {}
    for enrolment in enrolments:
        deduction_type = _effective_type(enrolment, month)
        if deduction_type is None:
            return [], [], (
                f'{enrolment.deduction_type.name}: no effective deduction rule '
                f'exists for {month:%B %Y}.'
            )
        try:
            amount, used_rate, rate_label, snapshot = _calculate_enrolment(
                enrolment,
                deduction_type,
                basic_pay,
                da_amount,
                gross_credits,
                rounding_rule,
            )
        except ValidationError as exc:
            return [], [], '; '.join(exc.messages)
        head_name = _unique_head_name(deduction_type.name, used_names)
        lines.append(SalaryLine(
            employee=employee,
            salary_month=salary_month,
            side=SalaryLine.Side.DEBIT,
            head_name=head_name,
            head_order=deduction_type.order_of_deduction,
            amount=amount,
            rate_or_percentage=used_rate,
            rate_label=rate_label,
            calculation_snapshot=snapshot,
        ))

        if deduction_type.code == 'nps-employee':
            if (
                deduction_type.rate_status != DeductionType.RateStatus.CONFIRMED
                or deduction_type.employer_rate is None
            ):
                return [], [], (
                    'NPS employer contribution rate is missing or unconfirmed.'
                )
            employer_base, employer_base_label = _basis_for(
                deduction_type.calculation_type,
                basic_pay,
                da_amount,
            )
            if employer_base is None:
                return [], [], (
                    'NPS employer contribution requires a percentage calculation basis.'
                )
            employer_amount = round_to_rupee(
                Decimal(employer_base)
                * deduction_type.employer_rate
                / Decimal('100'),
                rounding_rule,
            )
            employer_head = _unique_head_name(
                'NPS Employer Contribution',
                used_names,
            )
            lines.append(SalaryLine(
                employee=employee,
                salary_month=salary_month,
                side=SalaryLine.Side.EMPLOYER,
                head_name=employer_head,
                head_order=deduction_type.order_of_deduction,
                amount=employer_amount,
                rate_or_percentage=deduction_type.employer_rate,
                rate_label=f'Employer percentage of {employer_base_label}',
                calculation_snapshot={
                    'deduction_type_code': deduction_type.code,
                    'contribution': 'employer',
                    'calculation_base': employer_base,
                    'used_rate_or_amount': str(deduction_type.employer_rate),
                    'rounding_rule': rounding_rule,
                    'order_reference': deduction_type.order_reference,
                },
            ))

    loans = LoanAccount.objects.filter(
        employee=employee,
        status=LoanAccount.Status.ACTIVE,
        start_month__lte=month,
        balance__gt=0,
    ).order_by('start_month', 'pk')
    for account in loans:
        amount = min(account.installment_amount, account.balance)
        balance_after = account.balance - amount
        head_name = _unique_head_name(
            f'Loan recovery - {account.loan_type}',
            used_names,
        )
        lines.append(SalaryLine(
            employee=employee,
            salary_month=salary_month,
            side=SalaryLine.Side.DEBIT,
            head_name=head_name,
            head_order=32767,
            amount=amount,
            rate_or_percentage=Decimal(account.installment_amount),
            rate_label='Loan installment',
            calculation_snapshot={
                'loan_account_id': account.pk,
                'loan_type': account.loan_type,
                'installment_amount': account.installment_amount,
                'balance_before': account.balance,
                'balance_after': balance_after,
            },
        ))
        loan_recoveries.append({
            'loan_account_id': account.pk,
            'employee_id': employee.pk,
            'amount': amount,
            'balance_before': account.balance,
            'balance_after': balance_after,
            'head_name': head_name,
        })

    return lines, loan_recoveries, None


@transaction.atomic
def rollback_month_loan_recoveries(salary_month, actor):
    recoveries = list(
        LoanRecovery.objects.select_for_update()
        .filter(salary_month=salary_month)
        .select_related('loan_account')
    )
    for recovery in recoveries:
        later_recovery_exists = LoanRecovery.objects.filter(
            loan_account=recovery.loan_account,
            salary_month__month__gt=salary_month.month,
        ).exists()
        if later_recovery_exists:
            raise ValidationError(
                'This salary month cannot be reprocessed while a later month '
                'contains loan recoveries.'
            )

    for recovery in recoveries:
        account = recovery.loan_account
        if (
            account.recovered_so_far < recovery.amount
            or account.balance != recovery.balance_after
        ):
            raise ValidationError(
                f'The recovery history for loan account {account.pk} is inconsistent.'
            )
        account.recovered_so_far -= recovery.amount
        account.balance += recovery.amount
        if account.balance and account.status == LoanAccount.Status.COMPLETED:
            account.status = LoanAccount.Status.ACTIVE
        account.save(update_fields=(
            'recovered_so_far',
            'balance',
            'status',
            'updated_at',
        ))
        LoanRecovery.objects.filter(pk=recovery.pk).delete()
        AuditLog.objects.create(
            actor=actor,
            action='loan.installment.reversed_for_reprocessing',
            app_label='deductions',
            object_id=str(account.pk),
            details={
                'salary_month': salary_month.month.isoformat(),
                'amount': recovery.amount,
            },
        )


@transaction.atomic
def record_loan_recoveries(salary_month, recovery_data, actor):
    for recovery in recovery_data:
        account = LoanAccount.objects.select_for_update().get(
            pk=recovery['loan_account_id'],
        )
        line = SalaryLine.objects.get(
            employee_id=recovery['employee_id'],
            salary_month=salary_month,
            side=SalaryLine.Side.DEBIT,
            head_name=recovery['head_name'],
        )
        if account.balance != recovery['balance_before']:
            raise ValidationError(
                f'Loan balance changed while processing {account.employee.employee_code}.'
            )
        LoanRecovery.objects.create(
            loan_account=account,
            salary_month=salary_month,
            salary_line=line,
            amount=recovery['amount'],
            balance_before=recovery['balance_before'],
            balance_after=recovery['balance_after'],
        )
        account.recovered_so_far += recovery['amount']
        account.balance = recovery['balance_after']
        if account.balance == 0:
            account.status = LoanAccount.Status.COMPLETED
        account.save(update_fields=(
            'recovered_so_far',
            'balance',
            'status',
            'updated_at',
        ))
        AuditLog.objects.create(
            actor=actor,
            action='loan.installment.recovered',
            app_label='deductions',
            object_id=str(account.pk),
            details={
                'salary_month': salary_month.month.isoformat(),
                'amount': recovery['amount'],
                'balance_after': recovery['balance_after'],
            },
        )
