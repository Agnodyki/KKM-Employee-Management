import re
from datetime import date

from django.core.exceptions import ValidationError
from django.db import models

from payscale.models import PayScheme


class RuleStatus(models.TextChoices):
    TO_CONFIRM = 'to_confirm', 'To be confirmed'
    CONFIRMED = 'confirmed', 'Confirmed'


class QualificationCategory(models.TextChoices):
    PHD = 'phd', 'PhD'
    MPHIL = 'mphil', 'M.Phil'
    NEITHER = 'neither', 'Neither M.Phil nor PhD'


class AdvanceQualificationCategory(models.TextChoices):
    PHD = 'phd', 'PhD'
    MPHIL = 'mphil', 'M.Phil'


def _validate_increment_dates(values):
    if not isinstance(values, list):
        raise ValidationError('Increment dates must be a list of MM-DD values.')
    for value in values:
        if not isinstance(value, str) or not re.fullmatch(r'\d{2}-\d{2}', value):
            raise ValidationError('Increment dates must use MM-DD format.')
        month, day = (int(part) for part in value.split('-'))
        try:
            date(2000, month, day)
        except ValueError as exc:
            raise ValidationError(f'{value} is not a valid month and day.') from exc


class IncrementRule(models.Model):
    scheme = models.CharField(max_length=30, choices=PayScheme.choices)
    increment_dates = models.JSONField(
        default=list,
        blank=True,
        help_text='Approved annual dates as MM-DD values, for example 01-01.',
    )
    minimum_qualifying_service_months = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )
    probation_months = models.PositiveSmallIntegerField(null=True, blank=True)
    first_increment_on_probation_completion = models.BooleanField(
        null=True,
        blank=True,
    )
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    status = models.CharField(
        max_length=16,
        choices=RuleStatus.choices,
        default=RuleStatus.TO_CONFIRM,
    )

    class Meta:
        ordering = ('scheme', '-effective_from', '-pk')
        constraints = [
            models.UniqueConstraint(
                fields=('scheme', 'effective_from'),
                name='increment_rule_scheme_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.get_scheme_display()} increment rule ({self.status})'

    def clean(self):
        super().clean()
        errors = {}
        try:
            _validate_increment_dates(self.increment_dates)
            if len(self.increment_dates) != len(set(self.increment_dates)):
                errors['increment_dates'] = 'Increment dates cannot be duplicated.'
        except ValidationError as exc:
            errors['increment_dates'] = exc.messages
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if self.status == RuleStatus.CONFIRMED:
            required = {
                'increment_dates': self.increment_dates,
                'minimum_qualifying_service_months': (
                    self.minimum_qualifying_service_months
                ),
                'probation_months': self.probation_months,
                'first_increment_on_probation_completion': (
                    self.first_increment_on_probation_completion
                ),
                'effective_from': self.effective_from,
                'order_reference': self.order_reference.strip(),
            }
            for field, value in required.items():
                if value is None or value == '' or value == []:
                    errors[field] = 'This value is required to confirm the rule.'
        if errors:
            raise ValidationError(errors)

    @classmethod
    def active_for(cls, scheme, on_date):
        return (
            cls.objects.filter(
                scheme=scheme,
                status=RuleStatus.CONFIRMED,
                effective_from__lte=on_date,
            )
            .filter(
                models.Q(effective_to__isnull=True)
                | models.Q(effective_to__gte=on_date)
            )
            .order_by('-effective_from', '-pk')
            .first()
        )


class AdvanceIncrementRule(models.Model):
    scheme = models.CharField(max_length=30, choices=PayScheme.choices)
    qualification_category = models.CharField(
        max_length=12,
        choices=AdvanceQualificationCategory.choices,
    )
    increments = models.PositiveSmallIntegerField(null=True, blank=True)
    enabled = models.BooleanField(default=False)
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)

    class Meta:
        ordering = ('scheme', 'qualification_category', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('scheme', 'qualification_category', 'effective_from'),
                name='advance_increment_scheme_qualification_effective_unique',
            ),
        ]

    def __str__(self):
        return (
            f'{self.get_scheme_display()} {self.get_qualification_category_display()} '
            f'advance increment'
        )

    def clean(self):
        super().clean()
        errors = {}
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if self.enabled:
            for field, value in (
                ('increments', self.increments),
                ('effective_from', self.effective_from),
                ('order_reference', self.order_reference.strip()),
            ):
                if value is None or value == '' or value == 0:
                    errors[field] = 'This value is required to enable the rule.'
        if errors:
            raise ValidationError(errors)

    @classmethod
    def active_for(cls, scheme, qualification_category, on_date):
        return (
            cls.objects.filter(
                scheme=scheme,
                qualification_category=qualification_category,
                enabled=True,
                effective_from__lte=on_date,
            )
            .filter(
                models.Q(effective_to__isnull=True)
                | models.Q(effective_to__gte=on_date)
            )
            .order_by('-effective_from', '-pk')
            .first()
        )


class CASStageRule(models.Model):
    from_level = models.ForeignKey(
        'payscale.PayLevel',
        on_delete=models.PROTECT,
        related_name='cas_rules_from',
    )
    to_level = models.ForeignKey(
        'payscale.PayLevel',
        on_delete=models.PROTECT,
        related_name='cas_rules_to',
    )
    qualification_category = models.CharField(
        max_length=12,
        choices=QualificationCategory.choices,
    )
    minimum_service_years = models.PositiveSmallIntegerField(null=True, blank=True)
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    status = models.CharField(
        max_length=16,
        choices=RuleStatus.choices,
        default=RuleStatus.TO_CONFIRM,
    )

    class Meta:
        ordering = (
            'from_level__scale_version',
            'from_level__level_code',
            'qualification_category',
            '-effective_from',
        )
        constraints = [
            models.UniqueConstraint(
                fields=(
                    'from_level',
                    'to_level',
                    'qualification_category',
                    'effective_from',
                ),
                name='cas_stage_qualification_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.from_level} to {self.to_level} ({self.status})'

    def clean(self):
        super().clean()
        errors = {}
        if self.from_level_id and self.to_level_id:
            if self.from_level_id == self.to_level_id:
                errors['to_level'] = (
                    'The destination level must differ from the current level.'
                )
            elif (
                self.from_level.scale_version.scheme
                != self.to_level.scale_version.scheme
            ):
                errors['to_level'] = 'CAS levels must use the same pay scheme.'
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if self.status == RuleStatus.CONFIRMED:
            required = {
                'minimum_service_years': self.minimum_service_years,
                'effective_from': self.effective_from,
                'order_reference': self.order_reference.strip(),
            }
            for field, value in required.items():
                if value is None or value == '':
                    errors[field] = 'This value is required to confirm the rule.'
        if errors:
            raise ValidationError(errors)


class CASRecord(models.Model):
    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='cas_records',
    )
    current_level = models.ForeignKey(
        'payscale.PayLevel',
        on_delete=models.PROTECT,
        related_name='cas_records',
    )
    entered_current_level_date = models.DateField()
    qualification_category = models.CharField(
        max_length=12,
        choices=QualificationCategory.choices,
    )
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)

    class Meta:
        ordering = ('employee', '-entered_current_level_date', '-pk')
        constraints = [
            models.UniqueConstraint(
                fields=('employee',),
                condition=models.Q(effective_to__isnull=True),
                name='cas_one_current_record_per_employee',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.current_level}'

    def clean(self):
        super().clean()
        errors = {}
        if self.effective_to and self.effective_to < self.entered_current_level_date:
            errors['effective_to'] = 'End date cannot be before the level entry date.'
        if self.employee_id and self.current_level_id and self.entered_current_level_date:
            assignment = (
                self.employee.payscale_assignments.filter(
                    effective_from__lte=self.entered_current_level_date,
                )
                .filter(
                    models.Q(effective_to__isnull=True)
                    | models.Q(effective_to__gte=self.entered_current_level_date)
                )
                .order_by('-effective_from', '-pk')
                .first()
            )
            if assignment is None:
                errors['current_level'] = (
                    'No pay assignment covers the selected level entry date.'
                )
            elif assignment.pay_level_id != self.current_level_id:
                errors['current_level'] = (
                    'The CAS level must match the pay assignment on the entry date.'
                )
        if errors:
            raise ValidationError(errors)

    @property
    def earliest_eligibility_date(self):
        from .services import calculate_cas_eligibility

        return calculate_cas_eligibility(self).earliest_eligibility_date


class IncrementHistory(models.Model):
    class Kind(models.TextChoices):
        ANNUAL = 'annual', 'Annual'
        ADVANCE = 'advance', 'Advance'
        STAGNATION = 'stagnation', 'Stagnation'
        PROMOTION = 'promotion', 'Promotion'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='increment_history',
    )
    date = models.DateField()
    old_basic = models.PositiveBigIntegerField()
    new_basic = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    order_reference = models.CharField(max_length=180)
    pay_assignment = models.ForeignKey(
        'payscale.EmployeePayAssignment',
        on_delete=models.PROTECT,
        related_name='increment_history',
    )

    class Meta:
        ordering = ('employee', '-date', '-pk')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'date', 'kind'),
                name='increment_history_employee_date_kind_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.get_kind_display()} on {self.date}'

    def clean(self):
        super().clean()
        if self.pay_assignment_id and self.employee_id:
            if self.pay_assignment.employee_id != self.employee_id:
                raise ValidationError(
                    {'pay_assignment': 'The assignment must belong to this employee.'}
                )
