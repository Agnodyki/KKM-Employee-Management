from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models

from core.models import AuditLog


def validate_attachment_size(upload):
    if upload.size > 10 * 1024 * 1024:
        raise ValidationError('Leave attachments must be 10 MB or smaller.')


class RuleStatus(models.TextChoices):
    TO_CONFIRM = 'to_confirm', 'To be confirmed'
    CONFIRMED = 'confirmed', 'Confirmed'


class LeaveRuleSet(models.Model):
    class Layer(models.TextChoices):
        KERALA = 'kerala_service_rules', 'Kerala Service Rules'
        UGC = 'ugc', 'UGC'
        KALAMANDALAM = 'kalamandalam', 'Kerala Kalamandalam special'

    name = models.CharField(max_length=140)
    layer = models.CharField(max_length=32, choices=Layer.choices)
    priority_order = models.PositiveSmallIntegerField(null=True, blank=True)
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    status = models.CharField(
        max_length=16,
        choices=RuleStatus.choices,
        default=RuleStatus.TO_CONFIRM,
    )

    class Meta:
        ordering = ('priority_order', 'name', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('name', 'effective_from'),
                name='leave_ruleset_name_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.get_layer_display()})'

    def clean(self):
        super().clean()
        errors = {}
        if self.effective_to and self.effective_from:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if self.status == RuleStatus.CONFIRMED:
            if not self.effective_from:
                errors['effective_from'] = 'A confirmed rule set needs an effective date.'
            if self.priority_order is None:
                errors['priority_order'] = 'Set the confirmed rule set priority.'
            if not self.order_reference.strip():
                errors['order_reference'] = (
                    'A confirmed rule set needs an order reference.'
                )
        if errors:
            raise ValidationError(errors)


class CategoryRuleSet(models.Model):
    category = models.ForeignKey(
        'employee.EmployeeOption',
        on_delete=models.PROTECT,
        related_name='leave_rule_assignments',
        limit_choices_to={'kind': 'category'},
    )
    rule_set = models.ForeignKey(
        LeaveRuleSet,
        on_delete=models.PROTECT,
        related_name='category_assignments',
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
        ordering = ('category', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('category', 'effective_from'),
                name='leave_category_ruleset_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.category} - {self.rule_set or "To be confirmed"}'

    def clean(self):
        super().clean()
        errors = {}
        if self.category_id and self.category.kind != 'category':
            errors['category'] = 'Choose an employee category.'
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if (
            self.rule_set_id
            and self.effective_from
            and self.rule_set.effective_from
            and self.effective_from < self.rule_set.effective_from
        ):
            errors['rule_set'] = (
                'The category mapping cannot start before its rule set.'
            )
        if self.status == RuleStatus.CONFIRMED:
            if not self.rule_set_id:
                errors['rule_set'] = 'Select the category rule set.'
            elif self.rule_set.status != RuleStatus.CONFIRMED:
                errors['rule_set'] = 'Select a confirmed leave rule set.'
            if not self.effective_from:
                errors['effective_from'] = (
                    'A confirmed category mapping needs an effective date.'
                )
            if not self.order_reference.strip():
                errors['order_reference'] = (
                    'A confirmed category mapping needs an order reference.'
                )
        if errors:
            raise ValidationError(errors)


class EmployeeLeaveRuleSet(models.Model):
    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='leave_rule_assignments',
    )
    rule_set = models.ForeignKey(
        LeaveRuleSet,
        on_delete=models.PROTECT,
        related_name='employee_assignments',
    )
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180)

    class Meta:
        ordering = ('employee', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'effective_from'),
                name='leave_employee_ruleset_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.rule_set}'

    def clean(self):
        super().clean()
        errors = {}
        if self.effective_to and self.effective_to < self.effective_from:
            errors['effective_to'] = 'End date cannot be before start date.'
        if not self.order_reference.strip():
            errors['order_reference'] = (
                'An employee rule override needs an order reference.'
            )
        if self.rule_set_id and self.rule_set.status != RuleStatus.CONFIRMED:
            errors['rule_set'] = 'Select a confirmed leave rule set.'
        if (
            self.rule_set_id
            and self.rule_set.effective_from
            and self.effective_from < self.rule_set.effective_from
        ):
            errors['rule_set'] = (
                'The employee assignment cannot start before its rule set.'
            )
        if errors:
            raise ValidationError(errors)


class LeaveType(models.Model):
    class Unit(models.TextChoices):
        WHOLE = 'whole', 'Whole days'
        HALF = 'half', 'Whole or half days'

    class CreditRule(models.TextChoices):
        FIXED_CALENDAR_YEAR = 'fixed_calendar_year', 'Fixed per calendar year'
        FIXED_FINANCIAL_YEAR = 'fixed_financial_year', 'Fixed per financial year'
        COMPLETED_SERVICE_YEAR = 'completed_service_year', 'Per completed service year'
        DUTY_DAYS = 'duty_days', 'Per N days of duty'
        NONE = 'none', 'No automatic credit'

    class CarryForward(models.TextChoices):
        LAPSE = 'lapse', 'Lapse'
        CARRY = 'carry', 'Carry forward'

    class PayEffect(models.TextChoices):
        FULL_PAY = 'full_pay', 'Full pay'
        HALF_PAY = 'half_pay', 'Half pay'
        NO_PAY = 'no_pay', 'No pay'

    class HalfPayBasis(models.TextChoices):
        BASIC = 'basic', 'Basic pay'
        BASIC_PLUS_DA = 'basic_plus_da', 'Basic pay plus DA'
        GROSS_CREDITS = 'gross_credits', 'Gross credit lines'

    rule_set = models.ForeignKey(
        LeaveRuleSet,
        on_delete=models.PROTECT,
        related_name='leave_types',
    )
    code = models.SlugField(max_length=48)
    name = models.CharField(max_length=140)
    applicable_categories = models.ManyToManyField(
        'employee.EmployeeOption',
        blank=True,
        related_name='applicable_leave_types',
        limit_choices_to={'kind': 'category'},
    )
    applicable_sexes = models.ManyToManyField(
        'employee.EmployeeOption',
        blank=True,
        related_name='applicable_leave_types_by_sex',
        limit_choices_to={'kind': 'sex'},
    )
    all_sexes = models.BooleanField(null=True, blank=True)
    unit = models.CharField(max_length=12, choices=Unit.choices, blank=True)
    holidays_between_count = models.BooleanField(null=True, blank=True)
    balance_tracked = models.BooleanField(null=True, blank=True)
    credit_rule = models.CharField(max_length=32, choices=CreditRule.choices, blank=True)
    credit_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    credit_dates = models.JSONField(default=list, blank=True)
    duty_days_required = models.PositiveIntegerField(null=True, blank=True)
    maximum_balance = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    maximum_at_a_time = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    maximum_whole_service = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    carry_forward_rule = models.CharField(
        max_length=12,
        choices=CarryForward.choices,
        blank=True,
    )
    maximum_carry_forward = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    pay_effect = models.CharField(max_length=12, choices=PayEffect.choices, blank=True)
    half_pay_basis = models.CharField(
        max_length=20,
        choices=HalfPayBasis.choices,
        blank=True,
    )
    qualifying_for_increment = models.BooleanField(null=True, blank=True)
    qualifying_for_career_advancement = models.BooleanField(null=True, blank=True)
    qualifying_for_probation = models.BooleanField(null=True, blank=True)
    debit_account = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        related_name='debit_rules',
        null=True,
        blank=True,
    )
    debit_ratio = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        null=True,
        blank=True,
    )
    certificate_required = models.BooleanField(null=True, blank=True)
    minimum_days_per_application = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )
    maximum_days_per_application = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )
    encashable = models.BooleanField(null=True, blank=True)
    encashment_limit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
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
        ordering = ('rule_set__priority_order', 'code', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('rule_set', 'code', 'effective_from'),
                name='leave_type_ruleset_code_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.name} - {self.rule_set.name}'

    def clean(self):
        super().clean()
        errors = {}
        if self.credit_dates and (
            not isinstance(self.credit_dates, list)
            or any(
                not _valid_credit_date(item)
                for item in self.credit_dates
            )
        ):
            errors['credit_dates'] = (
                'Credit dates must be a list of MM-DD values.'
            )
        positive_fields = (
            'credit_amount',
            'maximum_balance',
            'maximum_at_a_time',
            'maximum_whole_service',
            'maximum_carry_forward',
            'minimum_days_per_application',
            'maximum_days_per_application',
            'encashment_limit',
            'debit_ratio',
        )
        for field in positive_fields:
            value = getattr(self, field)
            if value is not None and value < Decimal('0'):
                errors[field] = 'Enter a non-negative value.'
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if (
            self.minimum_days_per_application is not None
            and self.maximum_days_per_application is not None
            and self.minimum_days_per_application
            > self.maximum_days_per_application
        ):
            errors['maximum_days_per_application'] = (
                'Maximum days cannot be less than minimum days.'
            )
        if self.credit_rule == self.CreditRule.DUTY_DAYS:
            if self.duty_days_required is not None and self.duty_days_required < 1:
                errors['duty_days_required'] = 'Duty-day interval must be positive.'
        elif self.duty_days_required is not None:
            errors['duty_days_required'] = (
                'Duty-day interval is only used for per-N-duty-day credit.'
            )
        if self.debit_account_id and self.debit_ratio is None:
            errors['debit_ratio'] = 'Enter the debit ratio for the selected account.'
        if self.debit_ratio is not None and not self.debit_account_id:
            errors['debit_account'] = 'Select the account for the debit ratio.'
        if self.debit_ratio is not None and self.debit_ratio <= 0:
            errors['debit_ratio'] = 'Debit ratio must be greater than zero.'
        if self.status == RuleStatus.CONFIRMED:
            if not self.rule_set_id or self.rule_set.status != RuleStatus.CONFIRMED:
                errors['rule_set'] = (
                    'A confirmed leave rule must use a confirmed rule set.'
                )
            elif not self.rule_set.effective_from:
                errors['rule_set'] = (
                    'The rule set needs an effective date before leave rules can be confirmed.'
                )
            elif (
                self.effective_from
                and self.effective_from < self.rule_set.effective_from
            ):
                errors['effective_from'] = (
                    'A leave rule cannot start before its rule set.'
                )
            required = {
                'effective_from': self.effective_from,
                'order_reference': self.order_reference.strip(),
                'unit': self.unit,
                'holidays_between_count': self.holidays_between_count,
                'all_sexes': self.all_sexes,
                'balance_tracked': self.balance_tracked,
                'credit_rule': self.credit_rule,
                'carry_forward_rule': self.carry_forward_rule,
                'pay_effect': self.pay_effect,
                'qualifying_for_increment': self.qualifying_for_increment,
                'qualifying_for_career_advancement': (
                    self.qualifying_for_career_advancement
                ),
                'qualifying_for_probation': self.qualifying_for_probation,
                'certificate_required': self.certificate_required,
                'minimum_days_per_application': (
                    self.minimum_days_per_application
                ),
                'maximum_days_per_application': (
                    self.maximum_days_per_application
                ),
                'encashable': self.encashable,
            }
            for field, value in required.items():
                if value is None or value == '':
                    errors[field] = 'This field is required to confirm the leave rule.'
            if self.credit_rule and self.credit_rule != self.CreditRule.NONE:
                if self.credit_amount is None or self.credit_amount <= 0:
                    errors['credit_amount'] = (
                        'Enter a positive approved leave credit amount.'
                    )
                if self.balance_tracked is False:
                    errors['balance_tracked'] = (
                        'Automatic leave credits require a tracked balance.'
                    )
            elif self.credit_amount is not None:
                errors['credit_amount'] = (
                    'A no-credit rule cannot have a credit amount.'
                )
            if self.credit_rule in {
                self.CreditRule.FIXED_CALENDAR_YEAR,
                self.CreditRule.FIXED_FINANCIAL_YEAR,
            } and not self.credit_dates:
                errors['credit_dates'] = (
                    'Enter the approved credit dates for this rule.'
                )
            if self.credit_rule == self.CreditRule.DUTY_DAYS:
                if not self.duty_days_required:
                    errors['duty_days_required'] = (
                        'Enter the approved number of duty days per credit.'
                    )
            if (
                self.pay_effect == self.PayEffect.HALF_PAY
                and not self.half_pay_basis
            ):
                errors['half_pay_basis'] = (
                    'Select the approved pay basis for half-pay leave.'
                )
            if (
                self.pay_effect != self.PayEffect.HALF_PAY
                and self.half_pay_basis
            ):
                errors['half_pay_basis'] = (
                    'Half-pay basis is only used for half-pay leave.'
                )
            if self.balance_tracked and (
                not self.debit_account_id or self.debit_ratio is None
            ):
                errors['debit_account'] = (
                    'A tracked leave balance needs a debit account and ratio.'
                )
            if not self.balance_tracked and (
                self.debit_account_id or self.debit_ratio is not None
            ):
                errors['debit_account'] = (
                    'An untracked leave type cannot debit a leave account.'
                )
            if self.encashable and self.encashment_limit is None:
                errors['encashment_limit'] = (
                    'Enter the approved encashment limit.'
                )
        if errors:
            raise ValidationError(errors)


class LeaveHoliday(models.Model):
    date = models.DateField(unique=True)
    name = models.CharField(max_length=140)
    order_reference = models.CharField(max_length=180, blank=True)

    class Meta:
        ordering = ('date',)

    def __str__(self):
        return f'{self.date}: {self.name}'


class LeaveCombination(models.Model):
    leave_type = models.ForeignKey(
        LeaveType,
        on_delete=models.PROTECT,
        related_name='combinations',
    )
    related_leave_type = models.ForeignKey(
        LeaveType,
        on_delete=models.PROTECT,
        related_name='related_combinations',
    )
    may_be_taken_together = models.BooleanField(null=True, blank=True)
    may_be_in_continuation = models.BooleanField(null=True, blank=True)
    effective_from = models.DateField(null=True, blank=True)
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=180, blank=True)
    status = models.CharField(
        max_length=16,
        choices=RuleStatus.choices,
        default=RuleStatus.TO_CONFIRM,
    )

    class Meta:
        ordering = ('leave_type__code', 'related_leave_type__code', '-effective_from')
        constraints = [
            models.UniqueConstraint(
                fields=('leave_type', 'related_leave_type', 'effective_from'),
                name='leave_combination_effective_unique',
            ),
        ]

    def __str__(self):
        return f'{self.leave_type} / {self.related_leave_type}'

    def clean(self):
        super().clean()
        errors = {}
        if (
            self.leave_type_id
            and self.related_leave_type_id
            and self.leave_type.code == self.related_leave_type.code
        ):
            errors['related_leave_type'] = (
                'A leave type cannot be combined with itself.'
            )
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                errors['effective_to'] = 'End date cannot be before start date.'
        if self.status == RuleStatus.CONFIRMED:
            if self.may_be_taken_together is None:
                errors['may_be_taken_together'] = (
                    'Confirm whether the leave types may be taken together.'
                )
            if self.may_be_in_continuation is None:
                errors['may_be_in_continuation'] = (
                    'Confirm whether the leave types may be in continuation.'
                )
            if not self.effective_from:
                errors['effective_from'] = (
                    'A confirmed combination needs an effective date.'
                )
            if not self.order_reference.strip():
                errors['order_reference'] = (
                    'A confirmed combination needs an order reference.'
                )
        if errors:
            raise ValidationError(errors)


class LeaveWorkflowRole(models.Model):
    class Role(models.TextChoices):
        RECOMMENDER = 'recommender', 'Recommender'
        SANCTIONER = 'sanctioner', 'Sanctioning authority'

    role = models.CharField(max_length=16, choices=Role.choices)
    group = models.ForeignKey(
        Group,
        on_delete=models.PROTECT,
        related_name='leave_workflow_roles',
    )

    class Meta:
        ordering = ('role', 'group__name')
        constraints = [
            models.UniqueConstraint(
                fields=('role', 'group'),
                name='leave_workflow_role_group_unique',
            ),
        ]

    def __str__(self):
        return f'{self.get_role_display()}: {self.group}'


class LeaveApplication(models.Model):
    class Status(models.TextChoices):
        APPLIED = 'applied', 'Applied'
        RECOMMENDED = 'recommended', 'Recommended'
        SANCTIONED = 'sanctioned', 'Sanctioned'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'

    class DayPart(models.TextChoices):
        FULL_DAY = 'full_day', 'Full day'
        FIRST_HALF = 'first_half', 'First half'
        SECOND_HALF = 'second_half', 'Second half'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='leave_applications',
    )
    leave_type = models.ForeignKey(
        LeaveType,
        on_delete=models.PROTECT,
        related_name='applications',
    )
    from_date = models.DateField()
    to_date = models.DateField()
    day_part = models.CharField(
        max_length=12,
        choices=DayPart.choices,
        default=DayPart.FULL_DAY,
    )
    reason = models.TextField()
    attachment = models.FileField(
        upload_to='leave/applications/',
        validators=[FileExtensionValidator(
            allowed_extensions=('pdf', 'png', 'jpg', 'jpeg'),
        ), validate_attachment_size],
        blank=True,
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.APPLIED,
    )
    requested_days = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        editable=False,
    )
    approved_days = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        editable=False,
    )
    approved_to_date = models.DateField(null=True, blank=True)
    validation_issues = models.JSONField(default=list, blank=True)
    rule_snapshot = models.JSONField(default=dict, blank=True)
    override_reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='created_leave_applications',
        null=True,
        blank=True,
    )
    recommended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='recommended_leave_applications',
        null=True,
        blank=True,
    )
    recommended_at = models.DateTimeField(null=True, blank=True)
    sanctioned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='sanctioned_leave_applications',
        null=True,
        blank=True,
    )
    sanctioned_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='rejected_leave_applications',
        null=True,
        blank=True,
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='cancelled_leave_applications',
        null=True,
        blank=True,
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-from_date', 'employee__employee_code')

    def __str__(self):
        return f'{self.employee} - {self.leave_type} ({self.from_date})'

    def clean(self):
        super().clean()
        errors = {}
        if self.from_date and self.to_date and self.to_date < self.from_date:
            errors['to_date'] = 'End date cannot be before start date.'
        if self.approved_to_date and self.to_date:
            if self.approved_to_date < self.from_date:
                errors['approved_to_date'] = (
                    'Approved end date cannot be before the start date.'
                )
            if self.approved_to_date > self.to_date:
                errors['approved_to_date'] = (
                    'Approved end date cannot be after the requested end date.'
                )
        if self.day_part != self.DayPart.FULL_DAY and self.from_date != self.to_date:
            errors['day_part'] = 'A half-day application must cover one date.'
        if not self.reason.strip():
            errors['reason'] = 'Enter a reason for the leave application.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.pk and self.status != self.Status.APPLIED:
            raise ValidationError(
                'A new leave application must start in Applied status.'
            )
        if self.pk:
            old_status = type(self).objects.filter(pk=self.pk).values_list(
                'status',
                flat=True,
            ).first()
            if old_status != self.status:
                raise ValidationError(
                    'Use the leave workflow to change an application status.'
                )
            if self.status != self.Status.APPLIED:
                raise ValidationError(
                    'Only an applied leave request can be edited.'
                )
        return super().save(*args, **kwargs)


class LeaveCreditRun(models.Model):
    class Kind(models.TextChoices):
        HALF_YEAR = 'half_year', 'Half-year'
        YEAR_END = 'year_end', 'Year-end'

    period_start = models.DateField()
    period_end = models.DateField()
    kind = models.CharField(max_length=12, choices=Kind.choices)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='leave_credit_runs',
    )
    processed_at = models.DateTimeField(auto_now_add=True)
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ('-period_end', '-processed_at')
        constraints = [
            models.UniqueConstraint(
                fields=('period_start', 'period_end', 'kind'),
                name='leave_credit_run_period_kind_unique',
            ),
        ]

    def __str__(self):
        return f'{self.get_kind_display()}: {self.period_start} - {self.period_end}'

    def clean(self):
        super().clean()
        if self.period_end < self.period_start:
            raise ValidationError({
                'period_end': 'Period end cannot be before period start.',
            })


class LeaveDutyDays(models.Model):
    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='leave_duty_day_records',
    )
    period_start = models.DateField()
    period_end = models.DateField()
    duty_days = models.DecimalField(max_digits=8, decimal_places=2)
    order_reference = models.CharField(max_length=180)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='recorded_leave_duty_days',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('employee', 'period_start')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'period_start', 'period_end'),
                name='leave_duty_days_employee_period_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee}: {self.duty_days} duty days'

    def clean(self):
        super().clean()
        errors = {}
        if self.period_end < self.period_start:
            errors['period_end'] = 'Period end cannot be before period start.'
        if self.duty_days is not None and self.duty_days < Decimal('0'):
            errors['duty_days'] = 'Duty days cannot be negative.'
        if not self.order_reference.strip():
            errors['order_reference'] = (
                'Enter the attendance record or order reference.'
            )
        if errors:
            raise ValidationError(errors)


class LeaveLedger(models.Model):
    class EntryType(models.TextChoices):
        OPENING_BALANCE = 'opening_balance', 'Opening balance'
        ANNUAL_CREDIT = 'annual_credit', 'Annual credit'
        LEAVE_TAKEN = 'leave_taken', 'Leave taken'
        COMMUTATION = 'commutation', 'Commutation'
        LAPSE = 'lapse', 'Lapse'
        CORRECTION = 'correction', 'Correction'
        REVERSAL = 'reversal', 'Reversal'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='leave_ledger_entries',
    )
    leave_type = models.ForeignKey(
        LeaveType,
        on_delete=models.PROTECT,
        related_name='ledger_entries',
    )
    effective_date = models.DateField()
    entry_type = models.CharField(max_length=20, choices=EntryType.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=4)
    application = models.ForeignKey(
        LeaveApplication,
        on_delete=models.PROTECT,
        related_name='ledger_entries',
        null=True,
        blank=True,
    )
    credit_run = models.ForeignKey(
        LeaveCreditRun,
        on_delete=models.PROTECT,
        related_name='ledger_entries',
        null=True,
        blank=True,
    )
    source_key = models.CharField(max_length=180, blank=True)
    reason = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='created_leave_ledger_entries',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('effective_date', 'created_at', 'pk')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'leave_type', 'source_key'),
                condition=~models.Q(source_key=''),
                name='leave_ledger_source_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.leave_type.code}: {self.amount}'

    def clean(self):
        super().clean()
        errors = {}
        if self.entry_type in {
            self.EntryType.OPENING_BALANCE,
            self.EntryType.CORRECTION,
        } and not self.reason.strip():
            errors['reason'] = 'Enter a reason for this manual ledger entry.'
        if self.amount is not None and self.amount == 0:
            errors['amount'] = 'A ledger row must change the balance.'
        if self.entry_type in {
            self.EntryType.LEAVE_TAKEN,
            self.EntryType.COMMUTATION,
            self.EntryType.LAPSE,
        } and self.amount is not None and self.amount > 0:
            errors['amount'] = 'Debit ledger rows must be negative.'
        if (
            self.entry_type == self.EntryType.ANNUAL_CREDIT
            and self.amount is not None
            and self.amount < 0
        ):
            errors['amount'] = 'Credit ledger rows must be positive.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError(
                'Leave ledger entries are immutable; add a correction entry.'
            )
        self.full_clean()
        super().save(*args, **kwargs)
        AuditLog.objects.create(
            actor=self.created_by,
            action='leave.ledger.entry_created',
            app_label='leave',
            object_id=str(self.pk),
            details={
                'employee_id': self.employee_id,
                'leave_type_code': self.leave_type.code,
                'entry_type': self.entry_type,
                'amount': str(self.amount),
            },
        )
        return self

    def delete(self, *args, **kwargs):
        raise ValidationError(
            'Leave ledger entries are immutable; add a correction entry.'
        )


def _valid_credit_date(value):
    if (
        not isinstance(value, str)
        or len(value) != 5
        or value[2] != '-'
        or not value[:2].isdigit()
        or not value[3:].isdigit()
    ):
        return False
    try:
        date(2000, int(value[:2]), int(value[3:]))
    except ValueError:
        return False
    return True
