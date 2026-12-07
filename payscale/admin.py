from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse

from core.models import AuditLog, Module

from .forms import PayMatrixImportForm
from .models import (
    AllowanceType,
    DARate,
    Designation,
    EmployeePayAssignment,
    PayLevel,
    PayMatrix,
    PayScaleVersion,
    format_percentage,
)
from .services import save_matrix_rows, validate_matrix_workbook


class AuditedAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return (
            super().has_module_permission(request)
            and Module.objects.filter(app_label='payscale', enabled=True).exists()
        )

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
            app_label='payscale',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )


class AppendOnlyRuleAdmin(AuditedAdmin):
    def get_readonly_fields(self, request, obj=None):
        if obj:
            return tuple(field.name for field in self.model._meta.fields)
        return ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PayScaleVersion)
class PayScaleVersionAdmin(AppendOnlyRuleAdmin):
    list_display = ('name', 'scheme', 'effective_from', 'order_reference')
    list_filter = ('scheme', 'effective_from')
    search_fields = ('name', 'order_reference')


@admin.register(PayLevel)
class PayLevelAdmin(AppendOnlyRuleAdmin):
    list_display = ('level_code', 'name', 'scale_version')
    list_filter = ('scale_version__scheme', 'scale_version')
    search_fields = ('level_code', 'name', 'scale_version__name')


@admin.register(PayMatrix)
class PayMatrixAdmin(AppendOnlyRuleAdmin):
    change_list_template = 'admin/payscale/paymatrix/change_list.html'
    list_display = (
        'scale_version',
        'level',
        'cell_number',
        'basic_pay',
        'verification_status',
    )
    list_filter = ('verification_status', 'level__scale_version')
    search_fields = ('level__level_code', 'level__scale_version__name')

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return tuple(
                field.name
                for field in self.model._meta.fields
                if field.name != 'verification_status'
            )
        return ()

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'level__scale_version'
        )

    def scale_version(self, obj):
        return obj.level.scale_version

    scale_version.short_description = 'Scale version'

    def get_urls(self):
        custom_urls = [
            path(
                'import-matrix/',
                self.admin_site.admin_view(self.import_matrix_view),
                name='payscale_paymatrix_import',
            ),
        ]
        return custom_urls + super().get_urls()

    def import_matrix_view(self, request):
        if not self.has_add_permission(request):
            raise PermissionDenied

        errors = []
        preview_rows = None
        signed_preview = None
        form = PayMatrixImportForm()

        if request.method == 'POST' and 'confirm' in request.POST:
            try:
                preview = signing.loads(
                    request.POST.get('signed_preview', ''),
                    max_age=3600,
                )
                version = get_object_or_404(
                    PayScaleVersion,
                    pk=preview['version_id'],
                )
                rows = preview['rows']
                save_matrix_rows(version, rows, request.user)
            except (signing.BadSignature, KeyError, TypeError, ValidationError) as exc:
                errors = (
                    exc.messages
                    if isinstance(exc, ValidationError)
                    else ['Preview expired or invalid. Upload the workbook again.']
                )
            else:
                self.message_user(
                    request,
                    f'Imported {len(rows)} pay matrix cells.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse('admin:payscale_paymatrix_changelist')
                )
        elif request.method == 'POST':
            form = PayMatrixImportForm(request.POST, request.FILES)
            if form.is_valid():
                try:
                    rows, errors = validate_matrix_workbook(
                        form.cleaned_data['workbook'],
                        form.cleaned_data['scale_version'],
                    )
                except ValidationError as exc:
                    errors = exc.messages
                if not errors:
                    preview_rows = rows
                    signed_preview = signing.dumps({
                        'version_id': form.cleaned_data['scale_version'].pk,
                        'rows': rows,
                    })

        context = {
            **self.admin_site.each_context(request),
            'title': 'Import pay matrix',
            'opts': self.model._meta,
            'form': form,
            'errors': errors,
            'preview_rows': preview_rows,
            'signed_preview': signed_preview,
        }
        return render(
            request,
            'admin/payscale/paymatrix/import.html',
            context,
        )


@admin.register(Designation)
class DesignationAdmin(AppendOnlyRuleAdmin):
    list_display = (
        'name',
        'is_active',
        'category',
        'pay_level',
        'effective_from',
        'order_reference',
    )
    list_filter = ('is_active', 'category', 'pay_level__scale_version')
    search_fields = ('name', 'pay_level__level_code')

    actions = ('deactivate_designations', 'reactivate_designations')

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ('category', 'pay_level', 'effective_from', 'order_reference')
        return ()

    @admin.action(description='Deactivate selected designations')
    def deactivate_designations(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} designation(s) deactivated.')

    @admin.action(description='Reactivate selected designations')
    def reactivate_designations(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} designation(s) reactivated.')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmployeePayAssignment)
class EmployeePayAssignmentAdmin(AuditedAdmin):
    list_display = (
        'employee',
        'designation',
        'pay_level',
        'pay_matrix',
        'effective_from',
        'effective_to',
        'next_increment',
    )
    list_filter = (
        'designation__category',
        'pay_level__scale_version',
        'effective_from',
    )
    search_fields = ('employee__employee_code', 'employee__name', 'order_reference')

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'designation':
            object_id = request.resolver_match.kwargs.get('object_id')
            active_or_current = Q(is_active=True)
            if object_id:
                current = self.model.objects.filter(pk=object_id).values('designation_id').first()
                if current and current['designation_id']:
                    active_or_current |= Q(pk=current['designation_id'])
            kwargs['queryset'] = Designation.objects.filter(active_or_current)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'employee__category',
            'designation__pay_level__scale_version',
            'pay_level__scale_version',
            'pay_matrix__level__scale_version',
        )

    @admin.display(description='Next increment')
    def next_increment(self, assignment):
        if assignment is None or assignment.pk is None:
            return 'Save the pay assignment first'
        if not Module.objects.filter(app_label='increment', enabled=True).exists():
            return 'Increment module is off'
        from increment.services import get_employee_next_increment

        result = get_employee_next_increment(assignment.employee)
        if result.next_increment_date is None:
            return result.message
        if result.new_basic_pay is None:
            return f'{result.next_increment_date}: {result.message}'
        return f'{result.next_increment_date} (basic {result.new_basic_pay})'

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return (
                *tuple(
                    field.name
                    for field in self.model._meta.fields
                    if field.name != 'effective_to'
                ),
                'next_increment',
            )
        return ()


@admin.register(DARate)
class DARateAdmin(AppendOnlyRuleAdmin):
    list_display = (
        'scheme',
        'percentage_display',
        'effective_from',
        'payable_from',
        'order_reference',
    )
    list_filter = ('scheme', 'payable_from')
    search_fields = ('order_reference', 'notes')

    @admin.display(description='DA percentage', ordering='percentage')
    def percentage_display(self, obj):
        return format_percentage(obj.percentage)


@admin.register(AllowanceType)
class AllowanceTypeAdmin(AppendOnlyRuleAdmin):
    list_display = (
        'name',
        'calculation_type',
        'rate',
        'applicable_category',
        'effective_from',
        'taxable',
    )
    list_filter = ('calculation_type', 'applicable_category', 'taxable')
    search_fields = ('name', 'order_reference')
