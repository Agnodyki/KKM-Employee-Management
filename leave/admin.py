from django.contrib import admin, messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
import json

from core.models import AuditLog, Module

from .forms import (
    LeavePeriodForm,
    LeaveReportForm,
    LeaveRuleImportForm,
    LeaveTypeAdminForm,
    LeaveWorkflowForm,
)
from .imports import save_leave_rules, validate_leave_workbook
from .models import (
    CategoryRuleSet,
    EmployeeLeaveRuleSet,
    LeaveApplication,
    LeaveCombination,
    LeaveCreditRun,
    LeaveDutyDays,
    LeaveHoliday,
    LeaveLedger,
    LeaveRuleSet,
    LeaveType,
    LeaveWorkflowRole,
    RuleStatus,
)
from .reports import (
    employee_leave_balance_excel,
    leave_register_excel,
    month_wise_leave_summary_excel,
)
from .services import (
    check_leave_application,
    process_leave_period,
    transition_leave_application,
)


class LeaveAdmin(admin.ModelAdmin):
    def leave_module_enabled(self):
        return Module.objects.filter(
            app_label='leave',
            enabled=True,
        ).exists()

    def has_module_permission(self, request):
        return super().has_module_permission(request) and self.leave_module_enabled()

    def has_view_permission(self, request, obj=None):
        return (
            self.leave_module_enabled()
            and super().has_view_permission(request, obj)
        )

    def has_add_permission(self, request):
        return (
            self.leave_module_enabled()
            and super().has_add_permission(request)
        )

    def has_change_permission(self, request, obj=None):
        return (
            self.leave_module_enabled()
            and super().has_change_permission(request, obj)
        )

    def has_delete_permission(self, request, obj=None):
        return (
            self.leave_module_enabled()
            and super().has_delete_permission(request, obj)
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
            app_label='leave',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )

    def delete_model(self, request, obj):
        AuditLog.objects.create(
            actor=request.user,
            action=f'{obj._meta.model_name}.deleted',
            app_label='leave',
            object_id=str(obj.pk),
            details={},
        )
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            AuditLog.objects.create(
                actor=request.user,
                action=f'{obj._meta.model_name}.deleted',
                app_label='leave',
                object_id=str(obj.pk),
                details={},
            )
        super().delete_queryset(request, queryset)


class AppendOnlyLeaveRuleAdmin(LeaveAdmin):
    def get_readonly_fields(self, request, obj=None):
        if obj and obj.status == RuleStatus.CONFIRMED:
            fields = tuple(field.name for field in self.model._meta.fields)
            if self.model is LeaveType:
                return (*fields, 'applicable_categories', 'applicable_sexes')
            return fields
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LeaveRuleSet)
class LeaveRuleSetAdmin(AppendOnlyLeaveRuleAdmin):
    list_display = (
        'name',
        'layer',
        'priority_order',
        'effective_from',
        'effective_to',
        'status',
    )
    list_filter = ('layer', 'status')
    search_fields = ('name', 'order_reference')


@admin.register(CategoryRuleSet)
class CategoryRuleSetAdmin(AppendOnlyLeaveRuleAdmin):
    list_display = (
        'category',
        'rule_set',
        'effective_from',
        'effective_to',
        'status',
    )
    list_filter = ('category', 'status', 'rule_set__layer')
    search_fields = ('category__label', 'rule_set__name', 'order_reference')


@admin.register(EmployeeLeaveRuleSet)
class EmployeeLeaveRuleSetAdmin(LeaveAdmin):
    list_display = ('employee', 'rule_set', 'effective_from', 'effective_to')
    list_filter = ('rule_set__layer', 'effective_from')
    search_fields = ('employee__employee_code', 'employee__name', 'order_reference')

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return tuple(field.name for field in self.model._meta.fields)
        return ()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LeaveType)
class LeaveTypeAdmin(AppendOnlyLeaveRuleAdmin):
    form = LeaveTypeAdminForm
    change_list_template = 'admin/leave/leavetype/change_list.html'
    list_display = (
        'code',
        'name',
        'rule_set',
        'status',
        'effective_from',
        'order_reference',
    )
    list_filter = ('rule_set__layer', 'status', 'credit_rule', 'pay_effect')
    search_fields = ('code', 'name', 'rule_set__name', 'order_reference')

    def get_urls(self):
        custom = [
            path(
                'import-rules/',
                self.admin_site.admin_view(self.import_rules_view),
                name='leave_leavetype_import',
            ),
        ]
        return custom + super().get_urls()

    def import_rules_view(self, request):
        if (
            not self.has_module_permission(request)
            or not self.has_add_permission(request)
        ):
            raise PermissionDenied
        form = LeaveRuleImportForm(
            request.POST or None,
            request.FILES or None,
            initial={'rule_set': request.GET.get('rule_set')},
        )
        errors = []
        preview_rows = None
        signed_preview = None

        if request.method == 'POST' and 'confirm' in request.POST:
            try:
                preview = signing.loads(
                    request.POST.get('signed_preview', ''),
                    max_age=3600,
                )
                rule_set = get_object_or_404(
                    LeaveRuleSet,
                    pk=preview['rule_set_id'],
                )
                imported = save_leave_rules(
                    rule_set,
                    preview['rows'],
                    request.user,
                    preview.get('filename', ''),
                )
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
                    f'Imported {len(imported)} dated leave rules.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse('admin:leave_leavetype_changelist')
                )
        elif request.method == 'POST' and form.is_valid():
            try:
                rows, errors = validate_leave_workbook(
                    form.cleaned_data['workbook'],
                    form.cleaned_data['rule_set'],
                )
            except ValidationError as exc:
                errors = exc.messages
            if not errors:
                preview_rows = rows
                signed_preview = signing.dumps({
                    'rule_set_id': form.cleaned_data['rule_set'].pk,
                    'filename': form.cleaned_data['workbook'].name,
                    'rows': json.loads(json.dumps(rows, default=str)),
                })
        elif request.method == 'POST':
            errors = ['Correct the form errors before previewing the import.']

        context = {
            **self.admin_site.each_context(request),
            'title': 'Import leave rules',
            'opts': self.model._meta,
            'form': form,
            'errors': errors,
            'preview_rows': preview_rows,
            'signed_preview': signed_preview,
        }
        return render(request, 'admin/leave/import_rules.html', context)


@admin.register(LeaveCombination)
class LeaveCombinationAdmin(AppendOnlyLeaveRuleAdmin):
    list_display = (
        'leave_type',
        'related_leave_type',
        'may_be_taken_together',
        'may_be_in_continuation',
        'effective_from',
        'status',
    )
    list_filter = ('status', 'effective_from')
    search_fields = ('leave_type__code', 'related_leave_type__code', 'order_reference')


@admin.register(LeaveHoliday)
class LeaveHolidayAdmin(LeaveAdmin):
    list_display = ('date', 'name', 'order_reference')
    list_filter = ('date',)
    search_fields = ('name', 'order_reference')


@admin.register(LeaveWorkflowRole)
class LeaveWorkflowRoleAdmin(LeaveAdmin):
    list_display = ('role', 'group')
    list_filter = ('role',)
    search_fields = ('group__name',)


@admin.register(LeaveApplication)
class LeaveApplicationAdmin(LeaveAdmin):
    change_form_template = 'admin/leave/leaveapplication/change_form.html'
    list_display = (
        'employee',
        'leave_type',
        'from_date',
        'to_date',
        'requested_days',
        'status',
    )
    list_filter = ('status', 'leave_type__code', 'from_date')
    search_fields = (
        'employee__employee_code',
        'employee__name',
        'leave_type__code',
        'leave_type__name',
    )
    readonly_fields = (
        'status',
        'requested_days',
        'approved_days',
        'approved_to_date',
        'validation_issues',
        'rule_snapshot',
        'created_by',
        'recommended_by',
        'recommended_at',
        'sanctioned_by',
        'sanctioned_at',
        'rejected_by',
        'rejected_at',
        'cancelled_by',
        'cancelled_at',
        'created_at',
        'updated_at',
    )

    def get_urls(self):
        custom = [
            path(
                '<path:object_id>/workflow/',
                self.admin_site.admin_view(self.workflow_view),
                name='leave_leaveapplication_workflow',
            ),
        ]
        return custom + super().get_urls()

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.status != LeaveApplication.Status.APPLIED:
            return tuple(field.name for field in self.model._meta.fields)
        return super().get_readonly_fields(request, obj)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'employee',
            'leave_type__rule_set',
            'created_by',
            'sanctioned_by',
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'leave_type':
            kwargs['queryset'] = LeaveType.objects.filter(
                status=RuleStatus.CONFIRMED,
                rule_set__status=RuleStatus.CONFIRMED,
            ).select_related('rule_set')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if change and obj.status != LeaveApplication.Status.APPLIED:
            raise PermissionDenied(
                'Only applied leave requests can be edited. Use the workflow action.'
            )
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        issues, days = check_leave_application(obj)
        obj.validation_issues = issues
        obj.requested_days = days
        LeaveApplication.objects.filter(pk=obj.pk).update(
            validation_issues=issues,
            requested_days=days,
        )
        if issues:
            self.message_user(
                request,
                'Application saved with rule-check warnings. Review them before '
                'recommendation or sanction.',
                messages.WARNING,
            )
        AuditLog.objects.create(
            actor=request.user,
            action='leave.application.checked',
            app_label='leave',
            object_id=str(obj.pk),
            details={
                'issue_count': len(issues),
                'validation_issues': issues,
            },
        )

    def has_delete_permission(self, request, obj=None):
        return False

    def workflow_link(self, obj):
        url = reverse('admin:leave_leaveapplication_workflow', args=(obj.pk,))
        return url

    def workflow_view(self, request, object_id):
        application = get_object_or_404(
            LeaveApplication.objects.select_related(
                'employee',
                'leave_type',
            ),
            pk=object_id,
        )
        if not self.has_view_or_change_permission(request, application):
            raise PermissionDenied
        if not self.has_change_permission(request, application):
            raise PermissionDenied
        form = LeaveWorkflowForm(
            request.POST or None,
            application=application,
        )
        if request.method == 'POST' and form.is_valid():
            try:
                transition_leave_application(
                    application,
                    form.cleaned_data['action'],
                    request.user,
                    override_reason=form.cleaned_data['override_reason'],
                    approved_to_date=form.cleaned_data['approved_to_date'],
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
            else:
                self.message_user(
                    request,
                    'Leave application workflow updated.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse(
                        'admin:leave_leaveapplication_change',
                        args=(application.pk,),
                    )
                )
        return render(
            request,
            'admin/leave/application_workflow.html',
            {
                **self.admin_site.each_context(request),
                'title': f'Process leave application {application.pk}',
                'opts': self.model._meta,
                'application': application,
                'form': form,
            },
        )


@admin.register(LeaveCreditRun)
class LeaveCreditRunAdmin(LeaveAdmin):
    change_list_template = 'admin/leave/leavecreditrun/change_list.html'
    list_display = (
        'period_start',
        'period_end',
        'kind',
        'processed_by',
        'processed_at',
        'result_summary',
    )
    list_filter = ('kind', 'period_start')
    readonly_fields = tuple(field.name for field in LeaveCreditRun._meta.fields)

    def result_summary(self, obj):
        return (
            f'{obj.result.get("credited_rows", 0)} credits, '
            f'{obj.result.get("lapsed_rows", 0)} lapses'
        )

    result_summary.short_description = 'Result'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        if obj:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        custom = [
            path(
                'process-period/',
                self.admin_site.admin_view(self.process_period_view),
                name='leave_leavecreditrun_process',
            ),
        ]
        return custom + super().get_urls()

    def process_period_view(self, request):
        if not (
            self.has_module_permission(request)
            and (
                request.user.is_superuser
                or request.user.has_perm('leave.add_leavecreditrun')
            )
        ):
            raise PermissionDenied
        form = LeavePeriodForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                run = process_leave_period(
                    form.cleaned_data['period_start'],
                    form.cleaned_data['period_end'],
                    form.cleaned_data['kind'],
                    request.user,
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
            else:
                self.message_user(
                    request,
                    'Leave credits and year-end balance rules were processed.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse('admin:leave_leavecreditrun_change', args=(run.pk,))
                )
        return render(
            request,
            'admin/leave/process_period.html',
            {
                **self.admin_site.each_context(request),
                'title': 'Process leave period',
                'opts': self.model._meta,
                'form': form,
            },
        )


@admin.register(LeaveDutyDays)
class LeaveDutyDaysAdmin(LeaveAdmin):
    list_display = ('employee', 'period_start', 'period_end', 'duty_days', 'order_reference')
    list_filter = ('period_start', 'period_end')
    search_fields = ('employee__employee_code', 'employee__name', 'order_reference')
    readonly_fields = ('recorded_by', 'created_at')

    def save_model(self, request, obj, form, change):
        if not change:
            obj.recorded_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(LeaveLedger)
class LeaveLedgerAdmin(LeaveAdmin):
    change_list_template = 'admin/leave/leaveledger/change_list.html'
    list_display = (
        'effective_date',
        'employee',
        'leave_type',
        'entry_type',
        'amount',
        'created_by',
    )
    list_filter = ('entry_type', 'effective_date', 'leave_type__code')
    search_fields = (
        'employee__employee_code',
        'employee__name',
        'leave_type__code',
        'leave_type__name',
        'reason',
    )
    readonly_fields = ('created_by', 'created_at')

    def get_urls(self):
        custom = [
            path(
                'reports/',
                self.admin_site.admin_view(self.reports_view),
                name='leave_leaveledger_reports',
            ),
        ]
        return custom + super().get_urls()

    def has_change_permission(self, request, obj=None):
        if obj:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == 'entry_type':
            kwargs['choices'] = (
                (
                    LeaveLedger.EntryType.OPENING_BALANCE,
                    LeaveLedger.EntryType.OPENING_BALANCE.label,
                ),
                (
                    LeaveLedger.EntryType.CORRECTION,
                    LeaveLedger.EntryType.CORRECTION.label,
                ),
            )
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if change:
            raise PermissionDenied('Leave ledger entries are immutable.')
        if obj.entry_type not in {
            LeaveLedger.EntryType.OPENING_BALANCE,
            LeaveLedger.EntryType.CORRECTION,
        }:
            raise PermissionDenied(
                'Use the leave workflow or processing screen for system entries.'
            )
        obj.created_by = request.user
        obj.full_clean()
        super().save_model(request, obj, form, change)

    def reports_view(self, request):
        if (
            not self.has_module_permission(request)
            or not self.has_view_or_change_permission(request)
        ):
            raise PermissionDenied
        form = LeaveReportForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            values = form.cleaned_data
            if values['report_type'] == LeaveReportForm.ReportType.REGISTER:
                return leave_register_excel(
                    values['from_date'],
                    values['to_date'],
                )
            if values['report_type'] == LeaveReportForm.ReportType.BALANCE:
                return employee_leave_balance_excel(
                    values['employee'],
                    values['to_date'] or values['from_date'],
                )
            return month_wise_leave_summary_excel(
                values['from_date'],
                values['to_date'],
            )
        return render(
            request,
            'admin/leave/reports_form.html',
            {
                **self.admin_site.each_context(request),
                'title': 'Leave reports',
                'opts': self.model._meta,
                'form': form,
            },
        )
