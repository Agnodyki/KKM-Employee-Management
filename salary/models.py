import calendar
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class SalaryConfiguration(models.Model):
    class RoundingRule(models.TextChoices):
        HALF_UP = 'ROUND_HALF_UP', 'Nearest rupee, half up'
        HALF_EVEN = 'ROUND_HALF_EVEN', 'Nearest rupee, half to even'

    class PayslipLayout(models.TextChoices):
        A5_TWO_UP = 'a5_two_up', 'A5 payslips, two per A4 page'
        A4_ONE_UP = 'a4_one_up', 'A4 payslips, one per page'

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    institution_name = models.CharField(max_length=180)
    institution_address = models.TextField(blank=True)
    logo = models.ImageField(upload_to='salary/logos/', blank=True, null=True)
    salary_slip_title = models.CharField(max_length=120, default='SALARY SLIP')
    annual_report_title = models.CharField(
        max_length=180,
        default='Consolidated annual salary',
    )
    report_footer = models.CharField(max_length=255, blank=True)
    payslip_layout = models.CharField(
        max_length=20,
        choices=PayslipLayout.choices,
        default=PayslipLayout.A5_TWO_UP,
    )
    da_rounding_rule = models.CharField(
        max_length=20,
        choices=RoundingRule.choices,
        default=RoundingRule.HALF_UP,
    )

    def __str__(self):
        return self.institution_name

    def clean(self):
        super().clean()
        if self.pk != 1:
            raise ValidationError('Only the single salary configuration record is allowed.')
        if not self.institution_name.strip():
            raise ValidationError({'institution_name': 'Institution name is required.'})


class SalaryMonth(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        PROCESSED = 'processed', 'Processed'
        LOCKED = 'locked', 'Locked'

    month = models.DateField(unique=True)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='locked_salary_months',
        null=True,
        blank=True,
    )
    locked_at = models.DateTimeField(null=True, blank=True)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='processed_salary_months',
        null=True,
        blank=True,
    )
    processed_at = models.DateTimeField(null=True, blank=True)
    processed_employee_ids = models.JSONField(default=list, blank=True)
    processing_issues = models.JSONField(default=list, blank=True)
    increment_warnings = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-month',)
        permissions = [
            (
                'approve_locked_salary_month',
                'Can approve changes to a locked salary month',
            ),
        ]

    def __str__(self):
        return self.month.strftime('%B %Y')

    def clean(self):
        super().clean()
        if self.month and self.month.day != 1:
            raise ValidationError({'month': 'Select the first day of the salary month.'})
        if self.status == self.Status.LOCKED:
            errors = {}
            if not self.locked_by_id:
                errors['locked_by'] = 'A locked month must record who locked it.'
            if not self.locked_at:
                errors['locked_at'] = 'A locked month must record when it was locked.'
            if errors:
                raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            previous_status = SalaryMonth.objects.filter(pk=self.pk).values_list(
                'status',
                flat=True,
            ).first()
            if previous_status == self.Status.LOCKED:
                raise ValidationError(
                    'A locked month needs Admin approval before it can be changed.'
                )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.pk and SalaryMonth.objects.filter(
            pk=self.pk,
            status=self.Status.LOCKED,
        ).exists():
            raise ValidationError('A locked salary month cannot be deleted.')
        return super().delete(*args, **kwargs)


class SalaryMonthApproval(models.Model):
    salary_month = models.ForeignKey(
        SalaryMonth,
        on_delete=models.PROTECT,
        related_name='amendment_approvals',
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='salary_month_approvals',
    )
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)

    def __str__(self):
        return f'{self.salary_month} amendment approved by {self.approved_by}'

    def clean(self):
        super().clean()
        if not self.reason.strip():
            raise ValidationError({'reason': 'A reason is required.'})


class SalaryEmployeeInput(models.Model):
    salary_month = models.ForeignKey(
        SalaryMonth,
        on_delete=models.PROTECT,
        related_name='employee_inputs',
    )
    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='salary_inputs',
    )
    loss_of_pay_days = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ('salary_month', 'employee')
        constraints = [
            models.UniqueConstraint(
                fields=('salary_month', 'employee'),
                name='salary_employee_input_month_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.salary_month} inputs'

    def clean(self):
        super().clean()
        if (
            self.salary_month_id
            and self.employee_id
            and self.loss_of_pay_days is not None
        ):
            month = self.salary_month.month
            days_in_month = calendar.monthrange(month.year, month.month)[1]
            if self.loss_of_pay_days > days_in_month:
                raise ValidationError({
                    'loss_of_pay_days': (
                        f'Loss-of-pay days cannot exceed {days_in_month} '
                        'calendar days.'
                    ),
                })

    def save(self, *args, **kwargs):
        if self.salary_month_id and SalaryMonth.objects.filter(
            pk=self.salary_month_id,
            status=SalaryMonth.Status.LOCKED,
        ).exists():
            raise ValidationError(
                'A locked salary month needs Admin approval before inputs can change.'
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.salary_month_id and SalaryMonth.objects.filter(
            pk=self.salary_month_id,
            status=SalaryMonth.Status.LOCKED,
        ).exists():
            raise ValidationError(
                'A locked salary month needs Admin approval before inputs can change.'
            )
        return super().delete(*args, **kwargs)


class SalaryLine(models.Model):
    class Side(models.TextChoices):
        CREDIT = 'credit', 'Credit'
        DEBIT = 'debit', 'Debit'
        EMPLOYER = 'employer', 'Employer contribution'

    employee = models.ForeignKey(
        'employee.Employee',
        on_delete=models.PROTECT,
        related_name='salary_lines',
    )
    salary_month = models.ForeignKey(
        SalaryMonth,
        on_delete=models.PROTECT,
        related_name='lines',
    )
    side = models.CharField(max_length=8, choices=Side.choices)
    head_name = models.CharField(max_length=100)
    head_order = models.PositiveSmallIntegerField(default=0)
    amount = models.PositiveBigIntegerField()
    taxable = models.BooleanField(null=True, blank=True)
    rate_or_percentage = models.DecimalField(
        max_digits=16,
        decimal_places=4,
        null=True,
        blank=True,
    )
    rate_label = models.CharField(max_length=80, blank=True)
    calculation_snapshot = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True)
    is_manual = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('employee', 'side', 'head_name')
        constraints = [
            models.UniqueConstraint(
                fields=('employee', 'salary_month', 'side', 'head_name'),
                name='salary_line_employee_month_side_head_unique',
            ),
        ]

    def __str__(self):
        return f'{self.employee} - {self.head_name} - {self.salary_month}'

    def clean(self):
        super().clean()
        errors = {}
        if not self.head_name or not self.head_name.strip():
            errors['head_name'] = 'A salary head name is required.'
        if self.is_manual and (not self.reason or not self.reason.strip()):
            errors['reason'] = 'Enter a reason for every manual salary line.'
        if self.is_manual and self.amount is not None and self.amount <= 0:
            errors['amount'] = 'Manual salary lines must be greater than zero.'
        if self.is_manual and self.rate_or_percentage is not None:
            errors['rate_or_percentage'] = (
                'Manual lines do not use a system rate or percentage.'
            )
        if self.is_manual and self.side == self.Side.EMPLOYER:
            errors['side'] = 'Employer contributions are generated by processing.'
        if self.is_manual and self.head_name and self.head_name.casefold() in {
            'basic pay',
            'da',
            'loss of pay',
            'half pay leave',
        }:
            errors['head_name'] = 'This head is generated by salary processing.'
        if (
            self.salary_month_id
            and self.employee_id
            and self.salary_month.status == SalaryMonth.Status.LOCKED
        ):
            errors['salary_month'] = (
                'A locked salary month needs Admin approval before it can change.'
            )
        if (
            self.salary_month_id
            and self.employee_id
            and self.is_manual
            and self.salary_month.status == SalaryMonth.Status.PROCESSED
            and self.employee_id not in self.salary_month.processed_employee_ids
        ):
            errors['employee'] = (
                'This employee was not processed successfully for the month.'
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.salary_month_id and SalaryMonth.objects.filter(
            pk=self.salary_month_id,
            status=SalaryMonth.Status.LOCKED,
        ).exists():
            raise ValidationError(
                'A locked salary month needs Admin approval before its lines can change.'
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if SalaryMonth.objects.filter(
            pk=self.salary_month_id,
            status=SalaryMonth.Status.LOCKED,
        ).exists():
            raise ValidationError(
                'A locked salary month needs Admin approval before its lines can change.'
            )
        return super().delete(*args, **kwargs)
