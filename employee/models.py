import calendar

from django.core.exceptions import ValidationError
from django.db import models


class EmployeeOption(models.Model):
    class Kind(models.TextChoices):
        SALUTATION = 'salutation', 'Salutation'
        SEX = 'sex', 'Sex'
        CATEGORY = 'category', 'Category'
        STATUS = 'status', 'Status'

    kind = models.CharField(max_length=20, choices=Kind.choices)
    code = models.SlugField(max_length=40)
    label = models.CharField(max_length=80)
    sort_order = models.PositiveIntegerField(default=100)
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ('kind', 'sort_order', 'label')
        constraints = [
            models.UniqueConstraint(
                fields=('kind', 'code'),
                name='employee_option_kind_code_unique',
            ),
            models.UniqueConstraint(
                fields=('kind', 'label'),
                name='employee_option_kind_label_unique',
            ),
        ]

    def __str__(self):
        return self.label


class Designation(models.Model):
    name = models.CharField(max_length=120, unique=True)
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ('name',)

    def __str__(self):
        return self.name


class Department(models.Model):
    name = models.CharField(max_length=120, unique=True)
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ('name',)

    def __str__(self):
        return self.name


class RetirementAgeRule(models.Model):
    age_years = models.PositiveSmallIntegerField(
        help_text='Configured by an administrator; do not enter a code default.'
    )
    effective_from = models.DateField(
        help_text='The rule applies to employees joining on or after this date.'
    )
    effective_to = models.DateField(null=True, blank=True)
    order_reference = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ('-effective_from',)

    def __str__(self):
        return f'{self.age_years} years from {self.effective_from}'

    def clean(self):
        super().clean()
        if self.age_years < 1:
            raise ValidationError({'age_years': 'Retirement age must be positive.'})
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValidationError(
                {'effective_to': 'End date cannot be before start date.'}
            )

    @classmethod
    def for_joining_date(cls, joining_date):
        return (
            cls.objects.filter(effective_from__lte=joining_date)
            .filter(
                models.Q(effective_to__isnull=True)
                | models.Q(effective_to__gte=joining_date)
            )
            .order_by('-effective_from', '-pk')
            .first()
        )


class Employee(models.Model):
    class HRAClass(models.TextChoices):
        A = 'A', 'Class A - Corporation'
        B = 'B', 'Class B - District-headquarters municipality'
        C = 'C', 'Class C - Other municipality'
        D = 'D', 'Class D - Panchayat'

    employee_code = models.CharField(max_length=40, unique=True)
    is_demo = models.BooleanField(default=False, editable=False)
    pen = models.CharField(max_length=40, blank=True)
    salutation = models.ForeignKey(
        EmployeeOption,
        on_delete=models.PROTECT,
        related_name='employees_by_salutation',
        limit_choices_to={'kind': EmployeeOption.Kind.SALUTATION},
    )
    name = models.CharField(max_length=160)
    date_of_birth = models.DateField()
    sex = models.ForeignKey(
        EmployeeOption,
        on_delete=models.PROTECT,
        related_name='employees_by_sex',
        limit_choices_to={'kind': EmployeeOption.Kind.SEX},
    )
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    pan = models.CharField(max_length=20, blank=True)
    bank_name = models.CharField(max_length=120, blank=True)
    account_number = models.CharField(max_length=40, blank=True)
    ifsc = models.CharField(max_length=20, blank=True)
    date_of_joining = models.DateField()
    date_of_confirmation = models.DateField(null=True, blank=True)
    phd_date = models.DateField(
        null=True,
        blank=True,
        help_text='Optional date only; the PhD-holder flag is derived from Dr.',
    )
    category = models.ForeignKey(
        EmployeeOption,
        on_delete=models.PROTECT,
        related_name='employees_by_category',
        limit_choices_to={'kind': EmployeeOption.Kind.CATEGORY},
    )
    designation = models.ForeignKey(
        Designation,
        on_delete=models.PROTECT,
        related_name='employees',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='employees',
    )
    status = models.ForeignKey(
        EmployeeOption,
        on_delete=models.PROTECT,
        related_name='employees_by_status',
        limit_choices_to={'kind': EmployeeOption.Kind.STATUS},
    )
    hra_class = models.CharField(
        max_length=1,
        choices=HRAClass.choices,
        default=HRAClass.D,
        help_text='Kerala HRA station class used for the monthly percentage and limits.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('employee_code',)

    def __str__(self):
        return f'{self.employee_code} - {self.name}'

    @property
    def is_phd_holder(self):
        return self.salutation.code.casefold() == 'dr'

    @property
    def retirement_date(self):
        if not self.date_of_birth or not self.date_of_joining:
            return None
        rule = RetirementAgeRule.for_joining_date(self.date_of_joining)
        if rule is None:
            return None

        year = self.date_of_birth.year + rule.age_years
        month = self.date_of_birth.month
        day = min(
            self.date_of_birth.day,
            calendar.monthrange(year, month)[1],
        )
        return self.date_of_birth.replace(year=year, day=day)

    def clean(self):
        super().clean()
        option_fields = ('salutation', 'sex', 'category', 'status')
        expected_kinds = {
            'salutation': EmployeeOption.Kind.SALUTATION,
            'sex': EmployeeOption.Kind.SEX,
            'category': EmployeeOption.Kind.CATEGORY,
            'status': EmployeeOption.Kind.STATUS,
        }
        errors = {}
        for field in option_fields:
            option = getattr(self, field, None)
            if option and option.kind != expected_kinds[field]:
                errors[field] = 'Select an item from the matching list.'

        if self.date_of_confirmation and self.date_of_confirmation < self.date_of_joining:
            errors['date_of_confirmation'] = (
                'Confirmation date cannot be before the joining date.'
            )
        if self.date_of_birth and self.date_of_joining:
            if self.date_of_birth >= self.date_of_joining:
                errors['date_of_birth'] = 'Date of birth must be before joining.'
            elif RetirementAgeRule.for_joining_date(self.date_of_joining) is None:
                errors['date_of_joining'] = (
                    'Add an effective retirement-age rule for the joining date.'
                )
        if errors:
            raise ValidationError(errors)
