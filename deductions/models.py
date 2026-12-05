from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


class DeductionType(models.Model):
    class CalculationType(models.TextChoices):
        FIXED = 'fixed', 'Fixed amount'
        PERCENTAGE_BASIC = 'percentage_basic', 'Percentage of basic'
        PERCENTAGE_BASIC_DA = (
            'percentage_basic_da',
            'Percentage of basic plus DA',
        )
        SLAB = 'slab', 'Slab amount'

    class Category(models.TextChoices):
        ALL = 'all', 'All categories'
        TEACHING = 'teaching', 'Teaching'
        MINISTERIAL = 'ministerial', 'Ministerial'

    class RateStatus(models.TextChoices):
        TO_CONFIRM = 'to_confirm', 'Rate to be confirmed'
        CONFIRMED = 'confirmed', 'Confirmed'

    class SlabBasis(models.TextChoices):
        BASIC = 'basic', 'Basic pay'
        BASIC_PLUS_DA = 'basic_plus_da', 'Basic pay plus DA'
        GROSS_CREDITS = 'gross_credits', 'Gross credits'

    code = models.SlugField(max_length=40)
    name = models.CharField(max_length=120)
    calculation_type = models.CharField(
        max_length=24,
        choices=CalculationType.choices,
        blank=True,
    )
    slab_basis = models.CharField(
        max_length=20,
        choices=SlabBasis.choices,
        blank=True,
        help_text='Select the salary basis used to choose a slab band.',
    )
    rate = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        help_text='Fixed amount or percentage, as selected above.',
    )
    slab_rates = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            'Enter approved ordered bands with minimum, maximum, and amount keys. '
            'Only the last band may have a null maximum.'
        ),
    )
    employer_rate = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        help_text='NPS employer contribution percentage; enter only when approved.',
    )
    applicable_category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.ALL,
    )
    order_of_deduction = models.PositiveSmallIntegerField(default=100)
    effective_from = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    rate_status = models.CharField(
        max_length=16,
        choices=RateStatus.choices,
        default=RateStatus.TO_CONFIRM,
    )
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ('order_of_deduction', 'code', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('code', 'effective_from'),
                name='deduction_type_code_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.code})'

    def clean(self):
        super().clean()
        errors = {}
        percentage_types = {
            self.CalculationType.PERCENTAGE_BASIC,
            self.CalculationType.PERCENTAGE_BASIC_DA,
        }
        if self.effective_from and self.effective_from.day != 1:
            errors['effective_from'] = (
                'Effective-from must be the first day of a month.'
            )
        if self.rate is not None and self.rate < Decimal('0'):
            errors['rate'] = 'Rate or amount cannot be negative.'
        if self.employer_rate is not None and self.employer_rate < Decimal('0'):
            errors['employer_rate'] = 'Employer rate cannot be negative.'
        if self.calculation_type == self.CalculationType.SLAB:
            if self.rate is not None:
                errors['rate'] = 'Enter slab bands instead of a single rate.'
            if not isinstance(self.slab_rates, list):
                errors['slab_rates'] = 'Slab bands must be a list.'
            else:
                errors.update(self._validate_slab_rates())
        else:
            if self.slab_basis:
                errors['slab_basis'] = (
                    'A slab basis is only used by slab deductions.'
                )
            if self.slab_rates:
                errors['slab_rates'] = (
                    'Slab bands are only used by slab deductions.'
                )
        if self.employer_rate is not None:
            if self.code != 'nps-employee':
                errors['employer_rate'] = (
                    'An employer rate is only valid for the NPS employee type.'
                )
            elif self.calculation_type not in percentage_types:
                errors['calculation_type'] = (
                    'NPS employer contribution needs a percentage calculation basis.'
                )
        if self.rate_status == self.RateStatus.CONFIRMED:
            if not self.effective_from:
                errors['effective_from'] = (
                    'A confirmed rule needs an effective-from date.'
                )
            if not self.order_reference.strip():
                errors['order_reference'] = (
                    'A confirmed rule needs its order reference.'
                )
            if not self.calculation_type:
                errors['calculation_type'] = (
                    'Select a calculation type before confirming the rate.'
                )
            if self.calculation_type == self.CalculationType.SLAB:
                if not self.slab_rates:
                    errors['slab_rates'] = (
                        'Enter approved slab bands before confirming this rule.'
                    )
                if not self.slab_basis:
                    errors['slab_basis'] = (
                        'Select the salary basis before confirming a slab rule.'
                    )
            elif self.rate is None:
                errors['rate'] = (
                    'Enter an approved rate or amount before confirming this rule.'
                )
            if self.code == 'nps-employee' and self.employer_rate is None:
                errors['employer_rate'] = (
                    'Enter the approved NPS employer contribution rate.'
                )
        if errors:
            raise ValidationError(errors)

    def _validate_slab_rates(self):
        errors = {}
        previous_maximum = -1
        bands = self.slab_rates
        for index, band in enumerate(bands):
            if not isinstance(band, dict):
                errors['slab_rates'] = 'Each slab band must be an object.'
                return errors
            minimum = band.get('minimum')
            maximum = band.get('maximum')
            amount = band.get('amount')
            valid_minimum = (
                isinstance(minimum, int)
                and not isinstance(minimum, bool)
                and minimum == previous_maximum + 1
            )
            valid_maximum = maximum is None or (
                isinstance(maximum, int)
                and not isinstance(maximum, bool)
                and isinstance(minimum, int)
                and not isinstance(minimum, bool)
                and maximum >= minimum
            )
            valid_amount = (
                isinstance(amount, int)
                and not isinstance(amount, bool)
                and amount >= 0
            )
            if not valid_minimum or not valid_maximum or not valid_amount:
                errors['slab_rates'] = (
                    'Bands must start at zero, be contiguous, and contain '
                    'non-negative whole-rupee amounts.'
                )
                return errors
            if maximum is None and index != len(bands) - 1:
                errors['slab_rates'] = 'Only the last slab may have no upper limit.'
                return errors
            if maximum is not None:
                previous_maximum = maximum
            elif index != len(bands) - 1:
                errors['slab_rates'] = 'Only the last slab may have no upper limit.'
                return errors
        if bands and bands[0].get('minimum') != 0:
            errors['slab_rates'] = 'The first slab must start at zero.'
        if bands and bands[-1].get('maximum') is not None:
            errors['slab_rates'] = 'The final slab must have no upper limit.'
        return errors


class EmployeeDeduction(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        PAUSED = 'paused', 'Paused'
        ENDED = 'ended', 'Ended'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='deduction_enrolments',
    )
    deduction_type = models.ForeignKey(
        DeductionType,
        on_delete=models.PROTECT,
        related_name='employee_enrolments',
    )
    start_month = models.DateField()
    end_month = models.DateField(null=True, blank=True)
    amount_override = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text='Optional approved fixed amount override, in whole rupees.',
    )
    percentage_override = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        null=True,
        blank=True,
        help_text='Optional approved percentage override.',
    )
    reference_number = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('employee', 'deduction_type__order_of_deduction', 'start_month')

    def __str__(self):
        return f'{self.employee} - {self.deduction_type.name}'

    def clean(self):
        super().clean()
        errors = {}
        if self.start_month and self.start_month.day != 1:
            errors['start_month'] = 'Start month must be the first day of a month.'
        if self.end_month and self.end_month.day != 1:
            errors['end_month'] = 'End month must be the first day of a month.'
        if self.end_month and self.start_month and self.end_month < self.start_month:
            errors['end_month'] = 'End month cannot be before start month.'
        if self.amount_override is not None and self.percentage_override is not None:
            errors['amount_override'] = (
                'Enter an amount override or a percentage override, not both.'
            )
        if (
            self.percentage_override is not None
            and self.percentage_override < Decimal('0')
        ):
            errors['percentage_override'] = 'Percentage override cannot be negative.'
        if (
            self.percentage_override is not None
            and self.deduction_type_id
            and self.deduction_type.calculation_type not in {
                DeductionType.CalculationType.PERCENTAGE_BASIC,
                DeductionType.CalculationType.PERCENTAGE_BASIC_DA,
            }
        ):
            errors['percentage_override'] = (
                'Percentage overrides need a percentage calculation type.'
            )
        if self.employee_id and self.deduction_type_id and self.start_month:
            if (
                self.deduction_type.applicable_category
                not in (DeductionType.Category.ALL, self.employee.category.code)
            ):
                errors['deduction_type'] = (
                    'This deduction type does not apply to the employee category.'
                )
            overlaps = EmployeeDeduction.objects.filter(
                employee_id=self.employee_id,
                deduction_type__code=self.deduction_type.code,
                reference_number=self.reference_number,
                status__in=(self.Status.ACTIVE, self.Status.PAUSED),
            ).filter(
                models.Q(end_month__isnull=True)
                | models.Q(end_month__gte=self.start_month)
            )
            if self.end_month:
                overlaps = overlaps.filter(start_month__lte=self.end_month)
            if self.pk:
                overlaps = overlaps.exclude(pk=self.pk)
            if overlaps.exists():
                errors['start_month'] = (
                    'This deduction reference already has an overlapping enrolment.'
                )
        if errors:
            raise ValidationError(errors)


class LoanAccount(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        COMPLETED = 'completed', 'Completed'
        CLOSED = 'closed', 'Closed'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='loan_accounts',
    )
    loan_type = models.CharField(max_length=120)
    sanctioned_amount = models.PositiveBigIntegerField()
    installment_amount = models.PositiveBigIntegerField()
    number_of_installments = models.PositiveSmallIntegerField()
    start_month = models.DateField()
    recovered_so_far = models.PositiveBigIntegerField(default=0)
    balance = models.PositiveBigIntegerField(default=0)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('employee', 'start_month', 'loan_type')

    def __str__(self):
        return f'{self.employee} - {self.loan_type}'

    def clean(self):
        super().clean()
        errors = {}
        if self.start_month and self.start_month.day != 1:
            errors['start_month'] = 'Start month must be the first day of a month.'
        if self.sanctioned_amount is not None and self.sanctioned_amount <= 0:
            errors['sanctioned_amount'] = 'Sanctioned amount must be greater than zero.'
        if self.installment_amount is not None and self.installment_amount <= 0:
            errors['installment_amount'] = 'Installment must be greater than zero.'
        if (
            self.number_of_installments is not None
            and self.number_of_installments <= 0
        ):
            errors['number_of_installments'] = 'Enter at least one installment.'
        if (
            self.recovered_so_far is not None
            and self.sanctioned_amount is not None
            and self.recovered_so_far > self.sanctioned_amount
        ):
            errors['recovered_so_far'] = (
                'Recovered amount cannot exceed the sanctioned amount.'
            )
        if (
            self.sanctioned_amount is not None
            and self.recovered_so_far is not None
            and self.sanctioned_amount >= self.recovered_so_far
        ):
            self.balance = self.sanctioned_amount - self.recovered_so_far
            if (
                self.balance
                and self.installment_amount is not None
                and self.number_of_installments is not None
                and self.installment_amount * self.number_of_installments < self.balance
            ):
                errors['number_of_installments'] = (
                    'The installment schedule does not cover the loan balance.'
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if (
            self.sanctioned_amount is not None
            and self.recovered_so_far is not None
            and self.sanctioned_amount >= self.recovered_so_far
        ):
            self.balance = self.sanctioned_amount - self.recovered_so_far
        if self.balance == 0 and self.status != self.Status.CLOSED:
            self.status = self.Status.COMPLETED
        elif self.status == self.Status.COMPLETED and self.balance:
            self.status = self.Status.ACTIVE
        return super().save(*args, **kwargs)

    def schedule(self):
        actuals = {
            recovery.salary_month.month: recovery.amount
            for recovery in self.recoveries.select_related('salary_month').order_by(
                'salary_month__month'
            )
        }
        rows = []
        remaining = self.sanctioned_amount
        month = self.start_month
        for _index in range(self.number_of_installments):
            if remaining <= 0:
                break
            amount = actuals.get(month)
            is_recovered = amount is not None
            if amount is None:
                amount = min(self.installment_amount, remaining)
            amount = min(amount, remaining)
            rows.append({
                'month': month,
                'amount': amount,
                'recovered': is_recovered,
                'balance_after': remaining - amount,
            })
            remaining -= amount
            month = _next_month(month)
        return rows


class LoanRecovery(models.Model):
    loan_account = models.ForeignKey(
        LoanAccount,
        on_delete=models.PROTECT,
        related_name='recoveries',
    )
    salary_month = models.ForeignKey(
        'salary.SalaryMonth',
        on_delete=models.PROTECT,
        related_name='loan_recoveries',
    )
    salary_line = models.OneToOneField(
        'salary.SalaryLine',
        on_delete=models.PROTECT,
        related_name='loan_recovery',
    )
    amount = models.PositiveBigIntegerField()
    balance_before = models.PositiveBigIntegerField()
    balance_after = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('salary_month__month', 'loan_account')
        constraints = [
            models.UniqueConstraint(
                fields=('loan_account', 'salary_month'),
                name='loan_recovery_account_month_unique',
            ),
        ]

    def __str__(self):
        return f'{self.loan_account} - {self.salary_month}: {self.amount}'


def _next_month(value):
    year = value.year + (1 if value.month == 12 else 0)
    month = 1 if value.month == 12 else value.month + 1
    return date(year, month, 1)
