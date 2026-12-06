from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class TaxYear(models.Model):
    name = models.CharField(max_length=100)
    start_date = models.DateField(unique=True)
    end_date = models.DateField()

    class Meta:
        ordering = ('-start_date',)

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.start_date and (self.start_date.month, self.start_date.day) != (4, 1):
            raise ValidationError({'start_date': 'Tax year must start on 1 April.'})
        if self.start_date:
            expected_end = date(self.start_date.year + 1, 3, 31)
            if self.end_date != expected_end:
                raise ValidationError({
                    'end_date': 'Tax year must end on 31 March of the next year.',
                })


class TaxRuleImport(models.Model):
    class Status(models.TextChoices):
        INVALID = 'invalid', 'Invalid'
        PREVIEWED = 'previewed', 'Previewed'
        ACTIVATED = 'activated', 'Activated'
        ACTIVATION_REFUSED = 'activation_refused', 'Activation refused'

    file = models.FileField(upload_to='tax_rules/imports/')
    file_name = models.CharField(max_length=255)
    file_sha256 = models.CharField(max_length=64)
    validated_data = models.JSONField()
    validation_errors = models.JSONField(default=list, blank=True)
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='tax_rule_imports',
    )
    imported_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.PREVIEWED,
    )
    activation_error = models.TextField(blank=True)

    class Meta:
        ordering = ('-imported_at',)

    def __str__(self):
        return f'{self.file_name} ({self.imported_at:%Y-%m-%d})'


class TaxRuleConfiguration(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    require_verified_activation = models.BooleanField(
        default=True,
        help_text=(
            'When enabled, activation requires every rule row to be Verified '
            'and the rule set to have a verified-on date and verified-by name.'
        ),
    )
    institution_tan = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return 'Income tax configuration'

    def clean(self):
        super().clean()
        if self.pk != 1:
            raise ValidationError('Only the single income tax configuration is allowed.')


class TaxRuleSet(models.Model):
    tax_year = models.ForeignKey(
        TaxYear,
        on_delete=models.PROTECT,
        related_name='rule_sets',
    )
    name = models.CharField(max_length=120)
    version = models.PositiveIntegerField()
    effective_from = models.DateField()
    applicable_act = models.CharField(max_length=160)
    source = models.TextField()
    verified_on = models.DateField(null=True, blank=True)
    verified_by = models.CharField(max_length=120, blank=True)
    remarks = models.TextField(blank=True)
    active = models.BooleanField(default=False)
    source_import = models.OneToOneField(
        TaxRuleImport,
        on_delete=models.PROTECT,
        related_name='rule_set',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('tax_year', '-version')
        constraints = [
            models.UniqueConstraint(
                fields=('tax_year', 'version'),
                name='incometax_ruleset_year_version_unique',
            ),
        ]

    def __str__(self):
        return f'{self.name} v{self.version}'

    @property
    def is_verified(self):
        if not self.verified_on or not self.verified_by.strip():
            return False
        related = (
            self.slabs,
            self.parameters,
            self.surcharges,
            self.deductions,
            self.forms,
        )
        return all(
            item.status == TaxRuleRowStatus.VERIFIED
            for queryset in related
            for item in queryset.all()
        )

    def clean(self):
        super().clean()
        if (
            self.effective_from
            and self.tax_year_id
            and not self.tax_year.start_date <= self.effective_from <= self.tax_year.end_date
        ):
            raise ValidationError({
                'effective_from': 'Effective-from must be within the tax year.',
            })


class TaxRuleRowStatus(models.TextChoices):
    TO_VERIFY = 'to_verify', 'To verify'
    VERIFIED = 'verified', 'Verified'


class TaxRegime(models.TextChoices):
    NEW = 'new', 'New'
    OLD = 'old', 'Old'
    BOTH = 'both', 'Both'


class TaxAgeGroup(models.TextChoices):
    BELOW_60 = 'below_60', 'Below 60'
    AGE_60_TO_79 = '60_to_79', '60 to 79'
    AGE_80_AND_ABOVE = '80_and_above', '80 and above'


class TaxSlab(models.Model):
    rule_set = models.ForeignKey(
        TaxRuleSet,
        on_delete=models.PROTECT,
        related_name='slabs',
    )
    regime = models.CharField(max_length=8, choices=(
        (TaxRegime.NEW, 'New'),
        (TaxRegime.OLD, 'Old'),
    ))
    age_group = models.CharField(
        max_length=20,
        choices=TaxAgeGroup.choices,
        blank=True,
    )
    from_amount = models.PositiveBigIntegerField()
    to_amount = models.PositiveBigIntegerField(null=True, blank=True)
    rate = models.DecimalField(max_digits=8, decimal_places=6)
    status = models.CharField(
        max_length=12,
        choices=TaxRuleRowStatus.choices,
        default=TaxRuleRowStatus.TO_VERIFY,
    )
    source_notes = models.TextField(blank=True)

    class Meta:
        ordering = ('regime', 'age_group', 'from_amount')
        constraints = [
            models.UniqueConstraint(
                fields=('rule_set', 'regime', 'age_group', 'from_amount'),
                name='incometax_slab_start_unique',
            ),
        ]

    def __str__(self):
        return f'{self.get_regime_display()} slab from {self.from_amount}'

    def clean(self):
        super().clean()
        errors = {}
        if self.rate is None or not Decimal('0') <= self.rate <= Decimal('1'):
            errors['rate'] = 'Rate must be between 0 and 100 percent.'
        if self.to_amount is not None and self.to_amount <= self.from_amount:
            errors['to_amount'] = 'To must be greater than From.'
        if self.regime == TaxRegime.NEW and self.age_group:
            errors['age_group'] = 'New-regime slabs do not use age groups.'
        if self.regime == TaxRegime.OLD and not self.age_group:
            errors['age_group'] = 'Old-regime slabs require an age group.'
        if errors:
            raise ValidationError(errors)


class TaxRuleParameter(models.Model):
    rule_set = models.ForeignKey(
        TaxRuleSet,
        on_delete=models.PROTECT,
        related_name='parameters',
    )
    code = models.CharField(max_length=60)
    description = models.CharField(max_length=200)
    regime = models.CharField(max_length=8, choices=TaxRegime.choices)
    numeric_value = models.DecimalField(
        max_digits=16,
        decimal_places=6,
        null=True,
        blank=True,
    )
    text_value = models.TextField(blank=True)
    unit = models.CharField(max_length=40)
    status = models.CharField(
        max_length=12,
        choices=TaxRuleRowStatus.choices,
        default=TaxRuleRowStatus.TO_VERIFY,
    )
    source_notes = models.TextField(blank=True)

    class Meta:
        ordering = ('code', 'regime')
        constraints = [
            models.UniqueConstraint(
                fields=('rule_set', 'code'),
                name='incometax_parameter_code_unique',
            ),
        ]

    def __str__(self):
        return f'{self.code}: {self.description}'


class TaxSurcharge(models.Model):
    rule_set = models.ForeignKey(
        TaxRuleSet,
        on_delete=models.PROTECT,
        related_name='surcharges',
    )
    regime = models.CharField(
        max_length=8,
        choices=((TaxRegime.NEW, 'New'), (TaxRegime.OLD, 'Old')),
    )
    income_above = models.PositiveBigIntegerField()
    rate = models.DecimalField(max_digits=8, decimal_places=6)
    status = models.CharField(
        max_length=12,
        choices=TaxRuleRowStatus.choices,
        default=TaxRuleRowStatus.TO_VERIFY,
    )
    source_notes = models.TextField(blank=True)

    class Meta:
        ordering = ('regime', 'income_above')
        constraints = [
            models.UniqueConstraint(
                fields=('rule_set', 'regime', 'income_above'),
                name='incometax_surcharge_threshold_unique',
            ),
        ]

    def __str__(self):
        return f'{self.get_regime_display()} surcharge above {self.income_above}'

    def clean(self):
        super().clean()
        if self.rate is None or not Decimal('0') <= self.rate <= Decimal('1'):
            raise ValidationError({'rate': 'Rate must be between 0 and 100 percent.'})


class TaxDeductionRule(models.Model):
    rule_set = models.ForeignKey(
        TaxRuleSet,
        on_delete=models.PROTECT,
        related_name='deductions',
    )
    code = models.CharField(max_length=60)
    name = models.CharField(max_length=200)
    section_earlier_act = models.CharField(max_length=80, blank=True)
    section_2025_act = models.CharField(max_length=80, blank=True)
    allowed_old = models.BooleanField(default=False)
    allowed_new = models.BooleanField(default=False)
    limit = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        null=True,
        blank=True,
    )
    limit_type = models.CharField(max_length=40)
    status = models.CharField(
        max_length=12,
        choices=TaxRuleRowStatus.choices,
        default=TaxRuleRowStatus.TO_VERIFY,
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ('code',)
        constraints = [
            models.UniqueConstraint(
                fields=('rule_set', 'code'),
                name='incometax_deduction_code_unique',
            ),
        ]

    def __str__(self):
        return f'{self.code}: {self.name}'


class TaxForm(models.Model):
    rule_set = models.ForeignKey(
        TaxRuleSet,
        on_delete=models.PROTECT,
        related_name='forms',
    )
    purpose = models.CharField(max_length=160)
    earlier_name = models.CharField(max_length=80, blank=True)
    current_name = models.CharField(max_length=80)
    applies_from = models.DateField()
    status = models.CharField(
        max_length=12,
        choices=TaxRuleRowStatus.choices,
        default=TaxRuleRowStatus.TO_VERIFY,
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ('purpose',)
        constraints = [
            models.UniqueConstraint(
                fields=('rule_set', 'purpose'),
                name='incometax_form_purpose_unique',
            ),
        ]

    def __str__(self):
        return f'{self.purpose}: {self.current_name}'


class EmployeeTaxDeclaration(models.Model):
    class Regime(models.TextChoices):
        NEW = 'new', 'New'
        OLD = 'old', 'Old'

    class EmployerNPSCategory(models.TextChoices):
        GOVERNMENT = 'government', 'Government employer'
        OTHER = 'other', 'Other employer'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='tax_declarations',
    )
    tax_year = models.ForeignKey(
        TaxYear,
        on_delete=models.PROTECT,
        related_name='employee_declarations',
    )
    chosen_regime = models.CharField(max_length=8, choices=Regime.choices)
    age_group = models.CharField(max_length=20, choices=TaxAgeGroup.choices)
    other_income = models.PositiveBigIntegerField(default=0)
    rent_paid = models.PositiveBigIntegerField(null=True, blank=True)
    employer_nps_category = models.CharField(
        max_length=12,
        choices=EmployerNPSCategory.choices,
        blank=True,
        help_text='Select only when declaring an employer NPS contribution.',
    )
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('tax_year', 'employee')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'tax_year'),
                name='incometax_declaration_employee_year_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.tax_year} declaration'


class DeclaredTaxDeduction(models.Model):
    declaration = models.ForeignKey(
        EmployeeTaxDeclaration,
        on_delete=models.CASCADE,
        related_name='declared_deductions',
    )
    code = models.CharField(max_length=60)
    amount = models.PositiveBigIntegerField()
    details = models.TextField(blank=True)

    class Meta:
        ordering = ('code',)
        constraints = [
            models.UniqueConstraint(
                fields=('declaration', 'code'),
                name='incometax_declared_deduction_code_unique',
            ),
        ]

    def __str__(self):
        return f'{self.code}: {self.amount}'
