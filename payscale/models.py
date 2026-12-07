import calendar
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


def format_percentage(value):
    """Format a stored percentage without database padding zeros."""
    return f'{Decimal(value).normalize():f}%'


class PayScheme(models.TextChoices):
    UGC_TEACHING = 'ugc_teaching', 'UGC teaching'
    KERALA_STATE = 'kerala_state', 'Kerala State'


class EmployeeCategory(models.TextChoices):
    TEACHING = 'teaching', 'Teaching'
    MINISTERIAL = 'ministerial', 'Ministerial'


class HRAClass(models.TextChoices):
    A = 'A', 'Class A - Corporation'
    B = 'B', 'Class B - District-headquarters municipality'
    C = 'C', 'Class C - Other municipality'
    D = 'D', 'Class D - Panchayat'


class PayScaleVersion(models.Model):
    name = models.CharField(max_length=120, unique=True)
    scheme = models.CharField(max_length=30, choices=PayScheme.choices)
    effective_from = models.DateField()
    order_reference = models.CharField(max_length=160)

    class Meta:
        ordering = ('-effective_from', 'name')

    def __str__(self):
        return self.name


class PayLevel(models.Model):
    scale_version = models.ForeignKey(
        PayScaleVersion,
        on_delete=models.PROTECT,
        related_name='levels',
    )
    level_code = models.CharField(max_length=30)
    name = models.CharField(max_length=120)

    class Meta:
        ordering = ('scale_version', 'level_code')
        constraints = [
            models.UniqueConstraint(
                fields=('scale_version', 'level_code'),
                name='payscale_version_level_code_unique',
            ),
        ]

    def __str__(self):
        return f'{self.scale_version.name} - {self.level_code}'


class PayMatrix(models.Model):
    class VerificationStatus(models.TextChoices):
        TO_VERIFY = 'to_verify', 'To verify'
        VERIFIED = 'verified', 'Verified'

    level = models.ForeignKey(
        PayLevel,
        on_delete=models.PROTECT,
        related_name='cells',
    )
    cell_number = models.PositiveIntegerField()
    basic_pay = models.PositiveIntegerField()
    verification_status = models.CharField(
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.TO_VERIFY,
    )

    class Meta:
        ordering = ('level', 'cell_number')
        constraints = [
            models.UniqueConstraint(
                fields=('level', 'cell_number'),
                name='payscale_level_cell_unique',
            ),
        ]

    def __str__(self):
        return f'{self.level} cell {self.cell_number}'


class Designation(models.Model):
    name = models.CharField(max_length=160)
    is_active = models.BooleanField(
        default=True,
        help_text='Inactive designations are hidden from new staff selections.',
    )
    category = models.CharField(
        max_length=20,
        choices=EmployeeCategory.choices,
    )
    pay_level = models.ForeignKey(
        PayLevel,
        on_delete=models.PROTECT,
        related_name='designations',
        null=True,
    )
    effective_from = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=160, blank=True)

    class Meta:
        ordering = ('category', 'name')
        constraints = [
            models.UniqueConstraint(
                fields=('name', 'effective_from'),
                name='payscale_designation_version_unique',
            ),
        ]

    def __str__(self):
        if self.pay_level_id:
            return f'{self.name} ({self.pay_level.level_code})'
        return self.name

    def clean(self):
        super().clean()
        errors = {}
        if not self.effective_from:
            errors['effective_from'] = 'Effective-from date is required.'
        if not self.order_reference:
            errors['order_reference'] = 'Order reference is required.'
        if self.category and self.pay_level_id:
            if self.category == EmployeeCategory.TEACHING:
                expected_scheme = PayScheme.UGC_TEACHING
            else:
                expected_scheme = PayScheme.KERALA_STATE
            if self.pay_level.scale_version.scheme != expected_scheme:
                errors['pay_level'] = 'The pay level must use the category scheme.'
        if errors:
            raise ValidationError(errors)


class DARate(models.Model):
    scheme = models.CharField(max_length=30, choices=PayScheme.choices)
    percentage = models.DecimalField(max_digits=8, decimal_places=4)
    effective_from = models.DateField()
    payable_from = models.DateField(
        help_text='Enter the first day of the salary month this rate is payable.',
    )
    order_reference = models.CharField(max_length=160)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ('scheme', '-payable_from', '-effective_from', '-pk')

    def __str__(self):
        return (
            f'{self.get_scheme_display()} DA '
            f'{format_percentage(self.percentage)} from {self.payable_from:%Y-%m}'
        )

    def clean(self):
        super().clean()
        errors = {}
        if self.percentage < Decimal('0'):
            errors['percentage'] = 'DA percentage cannot be negative.'
        if self.payable_from and self.payable_from.day != 1:
            errors['payable_from'] = 'Payable-from must be the first day of a month.'
        if errors:
            raise ValidationError(errors)


class AllowanceType(models.Model):
    class CalculationType(models.TextChoices):
        FIXED = 'fixed', 'Fixed amount'
        PERCENTAGE = 'percentage', 'Percentage of basic'
        SLAB = 'slab', 'Slab'

    name = models.CharField(max_length=120)
    scheme = models.CharField(
        max_length=30,
        choices=PayScheme.choices,
        blank=True,
        help_text='Leave empty when the approved rule applies to both pay schemes.',
    )
    hra_class = models.CharField(
        max_length=1,
        choices=HRAClass.choices,
        blank=True,
        help_text='Set this for station-class HRA rules; leave empty for other allowances.',
    )
    calculation_type = models.CharField(
        max_length=20,
        choices=CalculationType.choices,
    )
    rate = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        help_text='Leave empty for slab-based allowances.',
    )
    minimum_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
    )
    maximum_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
    )
    slab_rates = models.JSONField(
        default=list,
        blank=True,
        help_text='Enter approved slab data only; no rates are preloaded.',
    )
    applicable_category = models.CharField(
        max_length=20,
        choices=EmployeeCategory.choices,
    )
    effective_from = models.DateField()
    order_reference = models.CharField(max_length=160)
    taxable = models.BooleanField()

    class Meta:
        ordering = ('name', '-effective_from', '-pk')

    def __str__(self):
        return f'{self.name} from {self.effective_from}'

    def clean(self):
        super().clean()
        errors = {}
        if self.calculation_type == self.CalculationType.SLAB:
            if self.rate is not None:
                errors['rate'] = 'Use slab rates instead of a single rate.'
            if not isinstance(self.slab_rates, list):
                errors['slab_rates'] = 'Slab rates must be a list.'
        elif self.rate is None:
            errors['rate'] = 'Enter a rate for fixed or percentage allowances.'
        if self.rate is not None and self.rate < Decimal('0'):
            errors['rate'] = 'Allowance rate cannot be negative.'
        if (
            self.minimum_amount is not None
            and self.maximum_amount is not None
            and self.maximum_amount < self.minimum_amount
        ):
            errors['maximum_amount'] = 'Maximum amount cannot be below minimum amount.'
        if errors:
            raise ValidationError(errors)


class EmployeePayAssignment(models.Model):
    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='payscale_assignments',
    )
    designation = models.ForeignKey(
        Designation,
        on_delete=models.PROTECT,
        related_name='employee_assignments',
    )
    pay_level = models.ForeignKey(
        PayLevel,
        on_delete=models.PROTECT,
        related_name='employee_assignments',
    )
    pay_matrix = models.ForeignKey(
        PayMatrix,
        on_delete=models.PROTECT,
        related_name='employee_assignments',
    )
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=160)

    class Meta:
        ordering = ('employee', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'effective_from'),
                name='payscale_employee_assignment_start_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.designation} from {self.effective_from}'

    def clean(self):
        super().clean()
        errors = {}
        if self.effective_to and self.effective_to < self.effective_from:
            errors['effective_to'] = 'End date cannot be before start date.'
        if self.designation_id and self.pay_level_id:
            if self.designation.pay_level_id != self.pay_level_id:
                errors['pay_level'] = (
                    'Pay level must match the designation pay level.'
                )
        if self.pay_matrix_id and self.pay_level_id:
            if self.pay_matrix.level_id != self.pay_level_id:
                errors['pay_matrix'] = (
                    'Pay matrix cell must belong to the selected pay level.'
                )
        if self.employee_id and self.designation_id:
            if self.employee.category.code != self.designation.category:
                errors['designation'] = (
                    'Designation category must match employee category.'
                )
            if (
                self.designation.effective_from is None
                or not self.designation.order_reference
            ):
                errors['designation'] = (
                    'Complete the designation effective date and order reference.'
                )
            elif self.designation.effective_from > self.effective_from:
                errors['designation'] = (
                    'Designation must be effective by the assignment start date.'
                )
        if self.pay_level_id and self.effective_from:
            if self.pay_level.scale_version.effective_from > self.effective_from:
                errors['pay_level'] = (
                    'Pay scale version must be effective by the assignment start date.'
                )
        if self.employee_id and self.effective_from:
            overlapping = EmployeePayAssignment.objects.filter(
                employee_id=self.employee_id,
                effective_from__lte=self.effective_to or date.max,
            ).filter(
                models.Q(effective_to__isnull=True)
                | models.Q(effective_to__gte=self.effective_from)
            )
            if self.pk:
                overlapping = overlapping.exclude(pk=self.pk)
            if overlapping.exists():
                errors['effective_from'] = (
                    'This assignment overlaps another pay assignment.'
                )
        if errors:
            raise ValidationError(errors)


def get_da_percentage(scheme, salary_month):
    """Return the DA percentage payable for a date within a salary month."""
    if not isinstance(salary_month, date):
        raise TypeError('salary_month must be a date.')

    scheme_code = getattr(scheme, 'value', scheme)
    month_end = date(
        salary_month.year,
        salary_month.month,
        calendar.monthrange(salary_month.year, salary_month.month)[1],
    )
    rate = (
        DARate.objects.filter(
            scheme=scheme_code,
            effective_from__lte=month_end,
            payable_from__lte=month_end,
        )
        .order_by('-payable_from', '-effective_from', '-pk')
        .first()
    )
    return rate.percentage if rate else None
