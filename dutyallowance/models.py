from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


class DutyType(models.Model):
    class CalculationType(models.TextChoices):
        FIXED = 'fixed', 'Fixed amount'
        PERCENTAGE_BASIC = 'percentage_basic', 'Percentage of basic'
        SLAB = 'slab', 'Slab amount by basic pay'

    class RateStatus(models.TextChoices):
        TO_CONFIRM = 'to_confirm', 'To be confirmed'
        CONFIRMED = 'confirmed', 'Confirmed'

    name = models.CharField(max_length=120, unique=True)
    calculation_type = models.CharField(
        max_length=24,
        choices=CalculationType.choices,
        blank=True,
    )
    rate = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        verbose_name='Amount or percentage',
        null=True,
        blank=True,
        help_text='Approved fixed amount or percentage of basic pay.',
    )
    taxable = models.BooleanField(null=True, blank=True)
    effective_from = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    rate_status = models.CharField(
        max_length=16,
        choices=RateStatus.choices,
        default=RateStatus.TO_CONFIRM,
    )
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ('name',)

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        errors = {}
        if self.rate is not None and self.rate < Decimal('0'):
            errors['rate'] = 'Rate or amount cannot be negative.'

        if self.calculation_type == self.CalculationType.SLAB:
            if self.rate is not None:
                errors['rate'] = 'Enter slab bands instead of a single rate.'
        elif self.rate is not None and self.rate <= Decimal('0'):
            errors['rate'] = 'Rate or amount must be greater than zero.'

        if self.rate_status == self.RateStatus.CONFIRMED:
            if not self.calculation_type:
                errors['calculation_type'] = 'Select a calculation type.'
            if not self.effective_from:
                errors['effective_from'] = (
                    'A confirmed allowance needs an effective-from date.'
                )
            if not self.order_reference.strip():
                errors['order_reference'] = (
                    'A confirmed allowance needs its order reference.'
                )
            if self.taxable is None:
                errors['taxable'] = (
                    'Confirm whether this allowance is taxable.'
                )
            if (
                self.calculation_type
                and self.calculation_type != self.CalculationType.SLAB
                and self.rate is None
            ):
                errors['rate'] = (
                    'Enter an approved amount or percentage before confirming.'
                )

        if errors:
            raise ValidationError(errors)


class DutyTypeSlab(models.Model):
    duty_type = models.ForeignKey(
        DutyType,
        on_delete=models.PROTECT,
        related_name='slabs',
    )
    minimum_basic = models.PositiveBigIntegerField(
        help_text='Inclusive lower bound for basic pay.',
    )
    maximum_basic = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        help_text='Inclusive upper bound; leave blank for no upper limit.',
    )
    amount = models.PositiveBigIntegerField()

    class Meta:
        ordering = ('minimum_basic',)
        constraints = [
            models.UniqueConstraint(
                fields=('duty_type', 'minimum_basic'),
                name='duty_type_slab_minimum_unique',
            ),
        ]

    def __str__(self):
        return f'{self.duty_type}: {self.minimum_basic}+'

    def clean(self):
        super().clean()
        errors = {}
        if (
            self.maximum_basic is not None
            and self.minimum_basic is not None
            and self.maximum_basic < self.minimum_basic
        ):
            errors['maximum_basic'] = (
                'Upper basic-pay bound cannot be below the lower bound.'
            )
        if self.amount is not None and self.amount <= 0:
            errors['amount'] = 'Slab amount must be greater than zero.'
        if errors:
            raise ValidationError(errors)


class DutyAssignment(models.Model):
    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='duty_assignments',
    )
    duty_type = models.ForeignKey(
        DutyType,
        on_delete=models.PROTECT,
        related_name='assignments',
    )
    from_date = models.DateField()
    to_date = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('employee', '-from_date', 'duty_type__name')

    def __str__(self):
        return f'{self.employee} - {self.duty_type}'

    def clean(self):
        super().clean()
        errors = {}
        if self.to_date and self.from_date and self.to_date < self.from_date:
            errors['to_date'] = 'End date cannot be before start date.'
        if self.employee_id and self.duty_type_id and self.from_date:
            overlaps = DutyAssignment.objects.filter(
                employee_id=self.employee_id,
                duty_type_id=self.duty_type_id,
            ).filter(
                models.Q(to_date__isnull=True)
                | models.Q(to_date__gte=self.from_date)
            )
            if self.to_date:
                overlaps = overlaps.filter(from_date__lte=self.to_date)
            if self.pk:
                overlaps = overlaps.exclude(pk=self.pk)
            if overlaps.exists():
                errors['from_date'] = (
                    'This employee already has an overlapping assignment '
                    'for the same duty type.'
                )
        if errors:
            raise ValidationError(errors)
