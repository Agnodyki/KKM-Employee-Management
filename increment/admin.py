from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import path, reverse
from django.utils import timezone

from core.models import AuditLog, Module
from .forms import (
    AdvanceIncrementForm,
    CASPromotionForm,
    CASRuleImportForm,
    IncrementMonthForm,
    IncrementRuleImportForm,
)
from .imports import (
    save_cas_rows,
    save_increment_rows,
    validate_cas_workbook,
    validate_increment_workbook,
)
from .models import (
    AdvanceIncrementRule,
    CASRecord,
    CASStageRule,
    IncrementHistory,
    IncrementRule,
)
from .services import (
    apply_advance_increment,
    calculate_cas_eligibility,
    employees_with_increment_in_month,
    record_cas_promotion,
)


class IncrementAdmin(admin.ModelAdmin):
    def increment_module_enabled(self):
        return Module.objects.filter(
            app_label='increment',
            enabled=True,
        ).exists()

    def has_module_permission(self, request):
        return super().has_module_permission(request) and self.increment_module_enabled()

    def has_view_permission(self, request, obj=None):
        return self.increment_module_enabled() and super().has_view_permission(
            request,
            obj,
        )

    def has_add_permission(self, request):
        return self.increment_module_enabled() and super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.increment_module_enabled() and super().has_change_permission(
            request,
            obj,
        )

    def has_delete_permission(self, request, obj=None):
        return self.increment_module_enabled() and super().has_delete_permission(
            request,
            obj,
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
            app_label='increment',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )

    def delete_model(self, request, obj):
        AuditLog.objects.create(
            actor=request.user,
            action=f'{obj._meta.model_name}.deleted',
            app_label='increment',
            object_id=str(obj.pk),
            details={},
        )
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            AuditLog.objects.create(
                actor=request.user,
                action=f'{obj._meta.model_name}.deleted',
                app_label='increment',
                object_id=str(obj.pk),
                details={},
            )
        super().delete_queryset(request, queryset)


class AppendOnlyConfirmedRuleAdmin(IncrementAdmin):
    def get_readonly_fields(self, request, obj=None):
        if obj and getattr(obj, 'status', None) == 'confirmed':
            return tuple(field.name for field in self.model._meta.fields)
        return ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IncrementRule)
class IncrementRuleAdmin(AppendOnlyConfirmedRuleAdmin):
    change_list_template = 'admin/increment/incrementrule/change_list.html'
    list_display = (
        'scheme',
        'status',
        'increment_dates',
        'minimum_qualifying_service_months',
        'probation_months',
        'effective_from',
        'order_reference',
    )
    list_filter = ('scheme', 'status', 'effective_from')
    search_fields = ('order_reference',)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        custom = [
            path(
                'import-rules/',
                self.admin_site.admin_view(self.import_rules_view),
                name='increment_incrementrule_import',
            ),
            path(
                'increment-calendar/',
                self.admin_site.admin_view(self.increment_calendar_view),
                name='increment_increment_calendar',
            ),
        ]
        return custom + super().get_urls()

    def import_rules_view(self, request):
        if not self.has_module_permission(request) or not self.has_add_permission(request):
            raise PermissionDenied
        form = IncrementRuleImportForm(request.POST or None, request.FILES or None)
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
                save_increment_rows(rows, request.user)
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
                    f'Imported {len(rows)} increment rules.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(reverse('admin:increment_incrementrule_changelist'))
        elif request.method == 'POST' and form.is_valid():
            try:
                rows, errors = validate_increment_workbook(
                    form.cleaned_data['workbook']
                )
            except ValidationError as exc:
                errors = exc.messages
            if not errors:
                preview_rows = rows
                signed_preview = signing.dumps({'rows': rows})
                preview_rows = [
                    (
                        row['scheme'],
                        ', '.join(row['increment_dates']),
                        row['minimum_qualifying_service_months'],
                        row['probation_months'],
                        row['first_increment_on_probation_completion'],
                        row['effective_from'],
                        row['effective_to'],
                        row['order_reference'],
                        row['status'],
                    )
                    for row in rows
                ]
        return render(request, 'admin/increment/import.html', {
            **self.admin_site.each_context(request),
            'title': 'Import increment rules',
            'opts': self.model._meta,
            'form': form,
            'errors': errors,
            'preview_rows': preview_rows,
            'signed_preview': signed_preview,
            'headers': (
                'Scheme',
                'Increment dates',
                'Minimum service months',
                'Probation months',
                'First increment on probation completion',
                'Effective from',
                'Effective to',
                'Order reference',
                'Status',
            ),
        })

    def increment_calendar_view(self, request):
        if not self.has_module_permission(request):
            raise PermissionDenied
        form = IncrementMonthForm(request.GET or None)
        rows = []
        if form.is_valid():
            try:
                rows = employees_with_increment_in_month(
                    form.cleaned_data['month']
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
        return render(request, 'admin/increment/calendar.html', {
            **self.admin_site.each_context(request),
            'title': 'Employees with increments this month',
            'opts': self.model._meta,
            'form': form,
            'rows': rows,
        })


@admin.register(AdvanceIncrementRule)
class AdvanceIncrementRuleAdmin(IncrementAdmin):
    change_list_template = 'admin/increment/advanceincrementrule/change_list.html'
    list_display = (
        'scheme',
        'qualification_category',
        'enabled',
        'increments',
        'effective_from',
        'effective_to',
        'order_reference',
    )
    list_filter = ('scheme', 'qualification_category', 'enabled')
    search_fields = ('order_reference',)

    def get_urls(self):
        custom = [
            path(
                'apply-advance/',
                self.admin_site.admin_view(self.apply_advance_view),
                name='increment_advance_apply',
            ),
        ]
        return custom + super().get_urls()

    def apply_advance_view(self, request):
        if not self.has_module_permission(request) or not super().has_change_permission(
            request,
        ):
            raise PermissionDenied
        form = AdvanceIncrementForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                history = apply_advance_increment(
                    form.cleaned_data['employee'],
                    form.cleaned_data['qualification_category'],
                    form.cleaned_data['effective_date'],
                    request.user,
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
            else:
                self.message_user(
                    request,
                    f'Advance increment recorded for {history.employee}.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(reverse('admin:increment_incrementhistory_changelist'))
        return render(request, 'admin/increment/action_form.html', {
            **self.admin_site.each_context(request),
            'title': 'Apply advance increment',
            'opts': self.model._meta,
            'form': form,
            'action_label': 'Apply advance increment',
        })


@admin.register(CASStageRule)
class CASStageRuleAdmin(AppendOnlyConfirmedRuleAdmin):
    change_list_template = 'admin/increment/casstagerule/change_list.html'
    list_display = (
        'from_level',
        'to_level',
        'qualification_category',
        'minimum_service_years',
        'effective_from',
        'status',
        'order_reference',
    )
    list_filter = (
        'qualification_category',
        'status',
        'from_level__scale_version__scheme',
    )
    search_fields = ('from_level__level_code', 'to_level__level_code', 'order_reference')

    def get_urls(self):
        custom = [
            path(
                'import-cas-rules/',
                self.admin_site.admin_view(self.import_cas_view),
                name='increment_casstagerule_import',
            ),
        ]
        return custom + super().get_urls()

    def import_cas_view(self, request):
        if not self.has_module_permission(request) or not self.has_add_permission(
            request,
        ):
            raise PermissionDenied
        form = CASRuleImportForm(request.POST or None, request.FILES or None)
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
                save_cas_rows(rows, request.user)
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
                    f'Imported {len(rows)} CAS rules.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(reverse('admin:increment_casstagerule_changelist'))
        elif request.method == 'POST' and form.is_valid():
            try:
                rows, errors = validate_cas_workbook(
                    form.cleaned_data['workbook'],
                    form.cleaned_data['scale_version'],
                )
            except ValidationError as exc:
                errors = exc.messages
            if not errors:
                preview_rows = rows
                signed_preview = signing.dumps({'rows': rows})
                preview_rows = [
                    (
                        row['from_level_code'],
                        row['to_level_code'],
                        row['qualification_category'],
                        row['minimum_service_years'],
                        row['effective_from'],
                        row['effective_to'],
                        row['order_reference'],
                        row['status'],
                    )
                    for row in rows
                ]
        return render(request, 'admin/increment/import.html', {
            **self.admin_site.each_context(request),
            'title': 'Import CAS rules',
            'opts': self.model._meta,
            'form': form,
            'errors': errors,
            'preview_rows': preview_rows,
            'signed_preview': signed_preview,
            'headers': (
                'From level',
                'To level',
                'Qualification',
                'Minimum service years',
                'Effective from',
                'Effective to',
                'Order reference',
                'Status',
            ),
        })


@admin.register(CASRecord)
class CASRecordAdmin(IncrementAdmin):
    change_list_template = 'admin/increment/casrecord/change_list.html'
    list_display = (
        'employee',
        'current_level',
        'qualification_category',
        'entered_current_level_date',
        'eligibility_date',
        'eligible_now',
        'effective_to',
    )
    list_filter = ('qualification_category', 'current_level')
    search_fields = ('employee__employee_code', 'employee__name', 'order_reference')
    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'employee',
            'current_level__scale_version',
        )

    def eligibility_date(self, obj):
        result = calculate_cas_eligibility(obj)
        return result.earliest_eligibility_date or result.message

    eligibility_date.short_description = 'Earliest eligibility'

    @admin.display(description='Eligible now', boolean=True)
    def eligible_now(self, obj):
        result = calculate_cas_eligibility(obj)
        if result.earliest_eligibility_date is None:
            return None
        return result.earliest_eligibility_date <= timezone.localdate()

    def get_urls(self):
        custom = [
            path(
                'record-promotion/',
                self.admin_site.admin_view(self.record_promotion_view),
                name='increment_cas_record_promotion',
            ),
        ]
        return custom + super().get_urls()

    def record_promotion_view(self, request):
        if not self.has_module_permission(request) or not (
            self.has_add_permission(request)
            or super().has_change_permission(request)
        ):
            raise PermissionDenied
        form = CASPromotionForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                record_cas_promotion(
                    form.cleaned_data['employee'],
                    designation=form.cleaned_data['designation'],
                    pay_level=form.cleaned_data['pay_level'],
                    pay_matrix=form.cleaned_data['pay_matrix'],
                    effective_date=form.cleaned_data['effective_date'],
                    qualification_category=form.cleaned_data[
                        'qualification_category'
                    ],
                    order_reference=form.cleaned_data['order_reference'],
                    actor=request.user,
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
            else:
                self.message_user(
                    request,
                    'CAS promotion recorded and a new pay assignment was created.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(reverse('admin:increment_casrecord_changelist'))
        return render(request, 'admin/increment/action_form.html', {
            **self.admin_site.each_context(request),
            'title': 'Record CAS promotion',
            'opts': self.model._meta,
            'form': form,
            'action_label': 'Record promotion and create pay assignment',
        })

    def has_change_permission(self, request, obj=None):
        return self.increment_module_enabled() and super().has_view_permission(
            request,
            obj,
        )

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return tuple(field.name for field in self.model._meta.fields) + (
                'eligibility_date',
                'eligible_now',
            )
        return ('eligibility_date', 'eligible_now')


@admin.register(IncrementHistory)
class IncrementHistoryAdmin(IncrementAdmin):
    list_display = (
        'employee',
        'date',
        'kind',
        'old_basic',
        'new_basic',
        'order_reference',
        'pay_assignment',
    )
    list_filter = ('kind', 'date')
    search_fields = ('employee__employee_code', 'employee__name', 'order_reference')
    readonly_fields = tuple(field.name for field in IncrementHistory._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return self.increment_module_enabled() and super().has_view_permission(
            request,
            obj,
        )

    def has_delete_permission(self, request, obj=None):
        return False
