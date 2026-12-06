from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.forms.models import BaseInlineFormSet
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import path, reverse
from django.utils import timezone

from core.models import AuditLog, Module

from .audit import save_audited_formset
from .forms import DutyTypeImportForm
from .imports import save_duty_type_rows, validate_duty_type_workbook
from .models import DutyAssignment, DutyType, DutyTypeSlab
from .services import current_duty_holders


def _module_enabled():
    return Module.objects.filter(
        app_label='dutyallowance',
        enabled=True,
    ).exists()


class DutyAllowanceAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return _module_enabled() and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return _module_enabled() and super().has_view_permission(request, obj)

    def has_add_permission(self, request):
        return _module_enabled() and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return _module_enabled() and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return _module_enabled() and super().has_delete_permission(request, obj)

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
            app_label='dutyallowance',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )

    def delete_model(self, request, obj):
        AuditLog.objects.create(
            actor=request.user,
            action=f'{obj._meta.model_name}.deleted',
            app_label='dutyallowance',
            object_id=str(obj.pk),
            details={},
        )
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            AuditLog.objects.create(
                actor=request.user,
                action=f'{obj._meta.model_name}.deleted',
                app_label='dutyallowance',
                object_id=str(obj.pk),
                details={},
            )
        super().delete_queryset(request, queryset)


class DutyTypeSlabInlineFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        duty_type = self.instance
        bands = [
            form.cleaned_data
            for form in self.forms
            if hasattr(form, 'cleaned_data')
            and form.cleaned_data
            and not form.cleaned_data.get('DELETE')
        ]
        if bands and duty_type.calculation_type != DutyType.CalculationType.SLAB:
            raise ValidationError(
                'Slab bands can only be used with the slab calculation type.'
            )
        if (
            duty_type.rate_status != DutyType.RateStatus.CONFIRMED
            or duty_type.calculation_type != DutyType.CalculationType.SLAB
        ):
            return
        if not bands:
            raise ValidationError(
                'Add at least one approved slab before confirming this rule.'
            )
        bands.sort(key=lambda band: band['minimum_basic'])
        previous_maximum = None
        for index, band in enumerate(bands):
            minimum = band['minimum_basic']
            maximum = band['maximum_basic']
            if index and previous_maximum is None:
                raise ValidationError(
                    'A slab without an upper limit must be the final slab.'
                )
            if previous_maximum is not None and minimum <= previous_maximum:
                raise ValidationError('Duty allowance slab ranges cannot overlap.')
            previous_maximum = maximum


class DutyTypeSlabInline(admin.TabularInline):
    model = DutyTypeSlab
    extra = 0
    formset = DutyTypeSlabInlineFormSet


@admin.register(DutyType)
class DutyTypeAdmin(DutyAllowanceAdmin):
    change_list_template = 'admin/dutyallowance/dutytype/change_list.html'
    list_display = (
        'name',
        'calculation_type',
        'rate',
        'taxable',
        'effective_from',
        'rate_status',
        'active',
    )
    list_filter = ('calculation_type', 'rate_status', 'active', 'taxable')
    search_fields = ('name', 'order_reference')
    inlines = (DutyTypeSlabInline,)

    def get_urls(self):
        custom = [
            path(
                'import-duty-types/',
                self.admin_site.admin_view(self.import_duty_types_view),
                name='dutyallowance_dutytype_import',
            ),
        ]
        return custom + super().get_urls()

    def save_formset(self, request, form, formset, change):
        save_audited_formset(request, formset)

    def import_duty_types_view(self, request):
        if not self.has_module_permission(request) or not self.has_add_permission(
            request,
        ):
            raise PermissionDenied
        form = DutyTypeImportForm(request.POST or None, request.FILES or None)
        errors = []
        preview_rows = None
        signed_preview = None
        if request.method == 'POST' and 'confirm' in request.POST:
            try:
                preview = signing.loads(
                    request.POST.get('signed_preview', ''),
                    max_age=3600,
                )
                rows = preview['rows']
                save_duty_type_rows(rows, request.user)
            except (
                signing.BadSignature,
                KeyError,
                TypeError,
                ValidationError,
            ) as exc:
                errors = (
                    exc.messages
                    if isinstance(exc, ValidationError)
                    else ['Preview expired or invalid. Upload the workbook again.']
                )
            else:
                self.message_user(
                    request,
                    f'Imported {len(rows)} duty types.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse('admin:dutyallowance_dutytype_changelist')
                )
        elif request.method == 'POST' and form.is_valid():
            try:
                rows, errors = validate_duty_type_workbook(
                    form.cleaned_data['workbook']
                )
            except ValidationError as exc:
                errors = exc.messages
            if not errors:
                signed_preview = signing.dumps({'rows': rows})
                preview_rows = [
                    (
                        row['name'],
                        row['calculation_type'] or 'To be confirmed',
                        row['rate'],
                        row['taxable'],
                        row['effective_from'],
                        row['order_reference'],
                        row['rate_status'],
                        row['active'],
                    )
                    for row in rows
                ]
        return render(request, 'admin/dutyallowance/import.html', {
            **self.admin_site.each_context(request),
            'title': 'Import duty types',
            'opts': self.model._meta,
            'form': form,
            'errors': errors,
            'preview_rows': preview_rows,
            'signed_preview': signed_preview,
            'headers': (
                'Name',
                'Calculation type',
                'Amount or percentage',
                'Taxable',
                'Effective from',
                'Order reference',
                'Rate status',
                'Active',
            ),
        })


class DutyAssignmentInline(admin.TabularInline):
    model = DutyAssignment
    extra = 0
    fields = (
        'duty_type',
        'from_date',
        'to_date',
        'order_reference',
        'remarks',
        'current_status',
    )
    readonly_fields = ('current_status',)

    @admin.display(description='Status')
    def current_status(self, assignment):
        if assignment.from_date is None:
            return ''
        today = timezone.localdate()
        if assignment.from_date > today:
            return 'Future'
        if assignment.to_date and assignment.to_date < today:
            return 'Past'
        return 'Current'


@admin.register(DutyAssignment)
class DutyAssignmentAdmin(DutyAllowanceAdmin):
    change_list_template = 'admin/dutyallowance/dutyassignment/change_list.html'
    list_display = (
        'employee',
        'duty_type',
        'from_date',
        'to_date',
        'order_reference',
    )
    list_filter = ('duty_type', 'from_date', 'to_date')
    search_fields = ('employee__employee_code', 'employee__name', 'order_reference')
    autocomplete_fields = ('employee',)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'employee',
            'duty_type',
        )

    def get_urls(self):
        custom = [
            path(
                'current-holders/',
                self.admin_site.admin_view(self.current_holders_view),
                name='dutyallowance_dutyassignment_current_holders',
            ),
        ]
        return custom + super().get_urls()

    def current_holders_view(self, request):
        if not self.has_module_permission(request):
            raise PermissionDenied
        return render(request, 'admin/dutyallowance/current_holders.html', {
            **self.admin_site.each_context(request),
            'title': 'Current duty holders and allowance amounts',
            'opts': self.model._meta,
            'rows': current_duty_holders(),
        })
