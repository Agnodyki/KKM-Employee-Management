from django import forms
from django.contrib import admin
from django.db.models import Q

from core.models import AuditLog, Module
from core.permissions import can_view_tax_data

from dutyallowance.admin import DutyAssignmentInline
from dutyallowance.audit import save_audited_formset
from dutyallowance.models import DutyAssignment
from payscale.models import PayScheme

from .models import (
    Department,
    Designation,
    Employee,
    EmployeeOption,
    RetirementAgeRule,
)


class AuditedEmployeeAdmin(admin.ModelAdmin):
    def save_model(self, request, obj, form, change):
        created = not change
        super().save_model(request, obj, form, change)
        AuditLog.objects.create(
            actor=request.user,
            action=(
                f'{obj._meta.model_name}.created'
                if created
                else f'{obj._meta.model_name}.updated'
            ),
            app_label='employee',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )


class PaySchemeFilter(admin.SimpleListFilter):
    title = 'pay scale'
    parameter_name = 'pay_scheme'

    def lookups(self, request, model_admin):
        return PayScheme.choices

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(
                payscale_assignments__pay_level__scale_version__scheme=self.value(),
            ).distinct()
        return queryset


@admin.register(Employee)
class EmployeeAdmin(AuditedEmployeeAdmin):
    inlines = (DutyAssignmentInline,)
    list_display = (
        'employee_code',
        'demo_label',
        'name',
        'category',
        'designation',
        'department',
        'pay_scale',
        'status',
        'retirement_date',
        'next_increment',
    )
    list_filter = (
        'category',
        'department',
        'designation',
        'status',
        PaySchemeFilter,
    )
    search_fields = ('employee_code', 'pen', 'name')
    readonly_fields = (
        'is_demo',
        'retirement_date',
        'is_phd_holder',
        'next_increment',
        'created_at',
        'updated_at',
    )
    fieldsets = (
        ('Identity', {
            'fields': (
                'employee_code', 'is_demo', 'pen', 'salutation', 'name',
                'date_of_birth', 'sex', 'is_phd_holder', 'phd_date',
            ),
        }),
        ('Contact', {
            'fields': ('address', 'phone', 'email'),
        }),
        ('Bank details', {
            'fields': ('pan', 'bank_name', 'account_number', 'ifsc'),
        }),
        ('Employment', {
            'fields': (
                'date_of_joining', 'date_of_confirmation', 'retirement_date',
                'category', 'designation', 'department', 'status',
                'next_increment',
            ),
        }),
        ('Record timestamps', {
            'fields': ('created_at', 'updated_at'),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name in {'employee_code', 'pen'} and formfield is not None:
            formfield.widget = forms.TextInput(attrs={
                'class': 'vTextField kkm-identifier-input',
                'autocomplete': 'off',
                'inputmode': 'text',
                'pattern': '[A-Za-z0-9-]+',
                'title': 'Use letters, numbers, or hyphens.',
            })
            formfield.help_text = 'Letters and numbers are accepted.'
        return formfield

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'salutation',
            'sex',
            'category',
            'designation',
            'department',
            'status',
        )

    @admin.display(description='Demo data')
    def demo_label(self, employee):
        return 'DEMO' if employee.is_demo else ''

    @admin.display(description='Pay scale', ordering='payscale_assignments__pay_level__scale_version__scheme')
    def pay_scale(self, employee):
        assignment = employee.payscale_assignments.order_by('-effective_from').first()
        if assignment is None:
            return 'Not assigned'
        return assignment.pay_level.scale_version.get_scheme_display()

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if can_view_tax_data(request.user):
            return fieldsets
        return [
            (
                title,
                {
                    **options,
                    'fields': tuple(
                        field
                        for field in options['fields']
                        if field != 'pan'
                    ),
                },
            )
            for title, options in fieldsets
        ]

    def get_inline_instances(self, request, obj=None):
        inlines = super().get_inline_instances(request, obj)
        if not Module.objects.filter(
            app_label='dutyallowance',
            enabled=True,
        ).exists():
            return [
                inline
                for inline in inlines
                if not isinstance(inline, DutyAssignmentInline)
            ]
        return inlines

    def save_formset(self, request, form, formset, change):
        if formset.model is DutyAssignment:
            save_audited_formset(request, formset)
            return
        super().save_formset(request, form, formset, change)

    @admin.display(description='Next increment')
    def next_increment(self, employee):
        if employee is None or employee.pk is None:
            return 'Save the employee and enter a pay assignment first'
        if not Module.objects.filter(app_label='increment', enabled=True).exists():
            return 'Increment module is off'
        from increment.services import get_employee_next_increment

        result = get_employee_next_increment(employee)
        if result.next_increment_date is None:
            return result.message
        if result.new_basic_pay is None:
            return f'{result.next_increment_date}: {result.message}'
        return f'{result.next_increment_date} (basic {result.new_basic_pay})'

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        option_kinds = {
            'salutation': EmployeeOption.Kind.SALUTATION,
            'sex': EmployeeOption.Kind.SEX,
            'category': EmployeeOption.Kind.CATEGORY,
            'status': EmployeeOption.Kind.STATUS,
        }
        kind = option_kinds.get(db_field.name)
        if kind:
            queryset = EmployeeOption.objects.filter(kind=kind, enabled=True)
            resolver_match = getattr(request, 'resolver_match', None)
            object_id = (
                resolver_match.kwargs.get('object_id')
                if resolver_match is not None
                else None
            )
            employee = self.get_object(request, object_id) if object_id else None
            if employee:
                current_option_id = getattr(employee, f'{db_field.name}_id')
                queryset = EmployeeOption.objects.filter(kind=kind).filter(
                    Q(enabled=True) | Q(pk=current_option_id)
                )
            kwargs['queryset'] = queryset
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmployeeOption)
class EmployeeOptionAdmin(AuditedEmployeeAdmin):
    list_display = ('kind', 'label', 'code', 'enabled', 'sort_order')
    list_filter = ('kind', 'enabled')
    list_editable = ('enabled', 'sort_order')
    search_fields = ('label', 'code')

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ('kind', 'code')
        return ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Department)
class DepartmentAdmin(AuditedEmployeeAdmin):
    list_display = ('name', 'enabled')
    list_editable = ('enabled',)
    search_fields = ('name',)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Designation)
class DesignationAdmin(AuditedEmployeeAdmin):
    list_display = ('name', 'enabled')
    list_editable = ('enabled',)
    search_fields = ('name',)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RetirementAgeRule)
class RetirementAgeRuleAdmin(AuditedEmployeeAdmin):
    list_display = ('age_years', 'effective_from', 'effective_to', 'order_reference')
    list_filter = ('effective_from',)
    ordering = ('-effective_from',)

    def has_delete_permission(self, request, obj=None):
        return False
