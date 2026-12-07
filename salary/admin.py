from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone

from core.models import AuditLog, Module
from core.permissions import can_view_tax_data
from payscale.models import DARate, PayScheme, format_percentage

from .forms import AmendmentApprovalForm, SalaryTemplateConfigurationForm
from .models import (
    SalaryConfiguration,
    SalaryEmployeeInput,
    SalaryLine,
    SalaryMonth,
    SalaryMonthApproval,
)
from .reports import (
    bank_transfer_excel,
    pay_bill_excel,
    pay_bill_pdf,
    payslips_pdf,
    sample_payslip_pdf,
)
from annual.reports import sample_annual_consolidated_pdf
from .services import (
    approve_locked_month_amendment,
    authorize_salary_admin,
    lock_salary_month,
    process_salary_month,
)


class SalaryAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return (
            super().has_module_permission(request)
            and Module.objects.filter(app_label='salary', enabled=True).exists()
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
            app_label='salary',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )


@admin.register(SalaryMonth)
class SalaryMonthAdmin(SalaryAdmin):
    change_form_template = 'admin/salary/salarymonth/change_form.html'
    list_display = (
        'month',
        'status',
        'processed_employee_count',
        'locked_by',
        'locked_at',
    )
    list_filter = ('status', 'month')
    readonly_fields = (
        'status',
        'locked_by',
        'locked_at',
        'processed_by',
        'processed_at',
        'processed_employee_ids',
        'processing_issues',
        'increment_warnings',
        'da_rates_summary',
        'created_at',
        'updated_at',
    )
    fieldsets = (
        (None, {'fields': ('month', 'status')}),
        ('Processing result', {
            'fields': (
                'processed_by',
                'processed_at',
                'processed_employee_ids',
                'processing_issues',
                'increment_warnings',
                'da_rates_summary',
            ),
        }),
        ('Lock details', {'fields': ('locked_by', 'locked_at')}),
        ('Record timestamps', {'fields': ('created_at', 'updated_at')}),
    )

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if can_view_tax_data(request.user):
            return fieldsets
        return tuple(
            (
                title,
                {
                    **options,
                    'fields': tuple(
                        'processing_issues_summary'
                        if field == 'processing_issues'
                        else field
                        for field in options['fields']
                    ),
                },
            )
            for title, options in fieldsets
        )

    @admin.display(description='Processing issues')
    def processing_issues_summary(self, obj):
        summary = []
        for issue in obj.processing_issues:
            if self._is_tax_issue(issue.get('reason', '')):
                summary.append({
                    'reason': (
                        'Tax calculation needs attention from an Admin or Officer.'
                    ),
                })
            else:
                summary.append(issue)
        return summary

    @admin.display(description='DA rates for this salary month')
    def da_rates_summary(self, obj):
        if not obj or not obj.month:
            return 'Save the salary month to see the applicable DA rates.'
        rows = []
        labels = dict(PayScheme.choices)
        for scheme in (PayScheme.UGC_TEACHING, PayScheme.KERALA_STATE):
            rate = DARate.objects.filter(
                scheme=scheme,
                effective_from__lte=obj.month,
                payable_from__lte=obj.month,
            ).order_by('-payable_from', '-effective_from', '-pk').first()
            label = labels.get(scheme, scheme)
            if rate:
                rows.append(
                    f'{label}: {format_percentage(rate.percentage)} '
                    f'({rate.order_reference})'
                )
            else:
                rows.append(f'{label}: not configured')
        return ' | '.join(rows)

    @staticmethod
    def _is_tax_issue(reason):
        normalized = reason.casefold()
        return any(
            marker in normalized
            for marker in (
                'income tax',
                'tax rule',
                'tax parameter',
                'taxable/exempt status',
                'taxable status',
                'deduction code',
                'deduction codes',
                'nps category',
            )
        )

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.status == SalaryMonth.Status.LOCKED:
            readonly = tuple(field.name for field in self.model._meta.fields)
        elif obj and obj.status == SalaryMonth.Status.PROCESSED:
            readonly = (*super().get_readonly_fields(request, obj), 'month')
        else:
            readonly = super().get_readonly_fields(request, obj)
        if not can_view_tax_data(request.user):
            return (*readonly, 'processing_issues_summary')
        return readonly

    def get_urls(self):
        custom = [
            path(
                '<path:object_id>/process/',
                self.admin_site.admin_view(self.process_view),
                name='salary_salarymonth_process',
            ),
            path(
                '<path:object_id>/lock/',
                self.admin_site.admin_view(self.lock_view),
                name='salary_salarymonth_lock',
            ),
            path(
                '<path:object_id>/approve-amendment/',
                self.admin_site.admin_view(self.approve_amendment_view),
                name='salary_salarymonth_approve_amendment',
            ),
            path(
                '<path:object_id>/payslips.pdf',
                self.admin_site.admin_view(self.payslips_view),
                name='salary_salarymonth_payslips',
            ),
            path(
                '<path:object_id>/pay-bill.xlsx',
                self.admin_site.admin_view(self.pay_bill_excel_view),
                name='salary_salarymonth_pay_bill_excel',
            ),
            path(
                '<path:object_id>/pay-bill.pdf',
                self.admin_site.admin_view(self.pay_bill_pdf_view),
                name='salary_salarymonth_pay_bill_pdf',
            ),
            path(
                '<path:object_id>/bank-transfers.xlsx',
                self.admin_site.admin_view(self.bank_transfer_view),
                name='salary_salarymonth_bank_transfers',
            ),
        ]
        return custom + super().get_urls()

    def processed_employee_count(self, obj):
        return len(obj.processed_employee_ids)

    processed_employee_count.short_description = 'Processed employees'

    def save_model(self, request, obj, form, change):
        if change and obj.status == SalaryMonth.Status.LOCKED:
            raise PermissionDenied(
                'Use Admin approval before changing a locked salary month.'
            )
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        return False

    def _month_for_request(self, request, object_id, *, change=True):
        month = get_object_or_404(SalaryMonth, pk=object_id)
        if not self.has_view_or_change_permission(request, month):
            raise PermissionDenied
        if change and not self.has_change_permission(request, month):
            raise PermissionDenied
        return month

    def process_view(self, request, object_id):
        month = self._month_for_request(request, object_id)
        if request.method == 'POST':
            try:
                result = process_salary_month(
                    month,
                    request.user,
                    request.POST.getlist('confirmed_increment_employee_ids'),
                )
            except ValidationError as exc:
                self.message_user(request, '; '.join(exc.messages), messages.ERROR)
            else:
                self.message_user(
                    request,
                    (
                        f'Processed {result["processed_employee_count"]} employees; '
                        f'{result["skipped_employee_count"]} skipped.'
                    ),
                    messages.SUCCESS if not result['issues'] else messages.WARNING,
                )
                for issue in result['issues']:
                    reason = issue['reason']
                    if (
                        not can_view_tax_data(request.user)
                        and self._is_tax_issue(reason)
                    ):
                        reason = (
                            'Tax calculation needs attention from an Admin or Officer.'
                        )
                    self.message_user(
                        request,
                        (
                            f'{issue["employee_code"]} ({issue["employee_name"]}): '
                            f'{reason}'
                        ),
                        messages.WARNING,
                    )
                for warning in result['increment_warnings']:
                    self.message_user(
                        request,
                        (
                            f'{warning["employee_code"]} '
                            f'({warning["employee_name"]}): {warning["message"]}'
                        ),
                        messages.WARNING,
                    )
            return HttpResponseRedirect(
                reverse('admin:salary_salarymonth_change', args=(month.pk,))
            )
        due_increments = []
        if Module.objects.filter(app_label='increment', enabled=True).exists():
            from increment.services import employees_with_increment_in_month

            due_increments = employees_with_increment_in_month(month.month)
        return render(request, 'admin/salary/salarymonth/action.html', {
            **self.admin_site.each_context(request),
            'title': f'Process salary for {month}',
            'message': (
                'Processing replaces calculated lines, keeps manual lines, '
                'and lists employees who are missing required pay data.'
            ),
            'opts': self.model._meta,
            'month': month,
            'due_increments': due_increments,
            'action_label': 'Process salary month',
        })

    def lock_view(self, request, object_id):
        month = self._month_for_request(request, object_id)
        if request.method == 'POST':
            try:
                lock_salary_month(month, request.user)
            except ValidationError as exc:
                self.message_user(request, '; '.join(exc.messages), messages.ERROR)
            else:
                self.message_user(request, f'{month} is now locked.', messages.SUCCESS)
            return HttpResponseRedirect(
                reverse('admin:salary_salarymonth_change', args=(month.pk,))
            )
        return render(request, 'admin/salary/salarymonth/action.html', {
            **self.admin_site.each_context(request),
            'title': f'Lock salary for {month}',
            'message': (
                'Locking prevents edits. Processing issues must be resolved first.'
            ),
            'opts': self.model._meta,
            'month': month,
            'action_label': 'Lock salary month',
        })

    def approve_amendment_view(self, request, object_id):
        month = self._month_for_request(request, object_id, change=False)
        if not authorize_salary_admin(request, month):
            raise PermissionDenied('Only an Admin may approve this amendment.')
        form = AmendmentApprovalForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                approve_locked_month_amendment(
                    month,
                    request.user,
                    form.cleaned_data['reason'],
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
            else:
                self.message_user(
                    request,
                    'Amendment approved. The month is open for correction and must be processed and locked again.',
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse('admin:salary_salarymonth_change', args=(month.pk,))
                )
        return render(request, 'admin/salary/salarymonth/approve_amendment.html', {
            **self.admin_site.each_context(request),
            'title': f'Approve changes to {month}',
            'opts': self.model._meta,
            'month': month,
            'form': form,
        })

    def _report_view(self, request, object_id, report):
        month = self._month_for_request(request, object_id, change=False)
        if (
            not can_view_tax_data(request.user)
            and SalaryLine.objects.filter(
                salary_month=month,
                head_name='Income Tax TDS',
            ).exists()
        ):
            raise PermissionDenied(
                'Tax-containing salary reports are restricted to Admin and Officer.'
            )
        try:
            return report(month)
        except ValidationError as exc:
            self.message_user(request, '; '.join(exc.messages), messages.ERROR)
            return HttpResponseRedirect(
                reverse('admin:salary_salarymonth_change', args=(month.pk,))
            )

    def payslips_view(self, request, object_id):
        return self._report_view(request, object_id, payslips_pdf)

    def pay_bill_excel_view(self, request, object_id):
        return self._report_view(request, object_id, pay_bill_excel)

    def pay_bill_pdf_view(self, request, object_id):
        return self._report_view(request, object_id, pay_bill_pdf)

    def bank_transfer_view(self, request, object_id):
        return self._report_view(request, object_id, bank_transfer_excel)


@admin.register(SalaryEmployeeInput)
class SalaryEmployeeInputAdmin(SalaryAdmin):
    list_display = ('salary_month', 'employee', 'loss_of_pay_days')
    list_filter = ('salary_month',)
    search_fields = ('employee__employee_code', 'employee__name')

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            'salary_month',
            'employee',
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'salary_month':
            kwargs['queryset'] = SalaryMonth.objects.exclude(
                status=SalaryMonth.Status.LOCKED
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if obj.salary_month.status == SalaryMonth.Status.LOCKED:
            raise PermissionDenied('Locked month inputs require Admin approval.')
        prior_status = obj.salary_month.status
        input_changed = not change or bool(form.changed_data)
        super().save_model(request, obj, form, change)
        if prior_status == SalaryMonth.Status.PROCESSED and input_changed:
            SalaryMonth.objects.filter(pk=obj.salary_month_id).update(
                status=SalaryMonth.Status.DRAFT,
                processed_by=None,
                processed_at=None,
                processed_employee_ids=[],
                processing_issues=[],
                increment_warnings=[],
                updated_at=timezone.now(),
            )
            AuditLog.objects.create(
                actor=request.user,
                action='salary.month.reopened_for_reprocessing',
                app_label='salary',
                object_id=str(obj.salary_month_id),
                details={
                    'reason': 'Loss-of-pay input changed',
                    'employee_id': obj.employee_id,
                },
            )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalaryLine)
class SalaryLineAdmin(SalaryAdmin):
    list_display = (
        'salary_month',
        'employee',
        'side',
        'head_name',
        'amount',
        'taxable',
        'is_manual',
    )
    list_filter = ('salary_month', 'side', 'is_manual')
    search_fields = ('employee__employee_code', 'employee__name', 'head_name')
    fields = (
        'salary_month',
        'employee',
        'side',
        'head_name',
        'amount',
        'taxable',
        'reason',
    )

    def get_list_display(self, request):
        list_display = super().get_list_display(request)
        if not can_view_tax_data(request.user):
            return tuple(field for field in list_display if field != 'taxable')
        return list_display

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if can_view_tax_data(request.user):
            return fieldsets
        return tuple(
            (
                title,
                {
                    **options,
                    'fields': tuple(
                        field
                        for field in options['fields']
                        if field != 'taxable'
                    ),
                },
            )
            for title, options in fieldsets
        )

    def get_queryset(self, request):
        queryset = super().get_queryset(request).select_related(
            'salary_month',
            'employee',
        )
        if not can_view_tax_data(request.user):
            queryset = queryset.exclude(head_name='Income Tax TDS')
        return queryset

    def get_readonly_fields(self, request, obj=None):
        if obj and (not obj.is_manual or obj.salary_month.status == SalaryMonth.Status.LOCKED):
            readonly = tuple(self.fields)
        else:
            readonly = ()
        if not can_view_tax_data(request.user):
            return tuple(field for field in readonly if field != 'taxable')
        return readonly

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'salary_month':
            kwargs['queryset'] = SalaryMonth.objects.exclude(
                status=SalaryMonth.Status.LOCKED
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if obj.salary_month.status == SalaryMonth.Status.LOCKED:
            raise PermissionDenied('Locked salary lines require Admin approval.')
        if change and not obj.is_manual:
            raise PermissionDenied('System-generated salary lines cannot be edited.')
        if not change:
            obj.is_manual = True
        obj.full_clean()
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalaryConfiguration)
class SalaryConfigurationAdmin(SalaryAdmin):
    list_display = ('institution_name', 'payslip_layout', 'da_rounding_rule')

    def get_urls(self):
        custom = [
            path(
                'templates/',
                self.admin_site.admin_view(self.templates_view),
                name='salary_salaryconfiguration_templates',
            ),
            path(
                'templates/sample-salary-slip.pdf',
                self.admin_site.admin_view(self.sample_salary_slip_view),
                name='salary_salaryconfiguration_sample_salary_slip',
            ),
            path(
                'templates/sample-consolidated-annual.pdf',
                self.admin_site.admin_view(self.sample_consolidated_annual_view),
                name='salary_salaryconfiguration_sample_consolidated_annual',
            ),
        ]
        return custom + super().get_urls()

    def templates_view(self, request):
        configuration = SalaryConfiguration.objects.filter(pk=1).first()
        if configuration is None:
            configuration = SalaryConfiguration(pk=1)
        if not self.has_change_permission(request, configuration):
            raise PermissionDenied
        form = SalaryTemplateConfigurationForm(
            request.POST or None,
            request.FILES or None,
            instance=configuration,
        )
        if request.method == 'POST' and form.is_valid():
            form.save()
            self.message_user(request, 'Report template settings saved.', messages.SUCCESS)
            return redirect('admin:salary_salaryconfiguration_templates')
        return render(request, 'admin/salary/templates.html', {
            **self.admin_site.each_context(request),
            'title': 'Report templates',
            'opts': self.model._meta,
            'form': form,
        })

    def sample_salary_slip_view(self, request):
        if not self.has_change_permission(request):
            raise PermissionDenied
        return sample_payslip_pdf()

    def sample_consolidated_annual_view(self, request):
        if not self.has_change_permission(request):
            raise PermissionDenied
        return sample_annual_consolidated_pdf()

    def has_add_permission(self, request):
        return not SalaryConfiguration.objects.filter(pk=1).exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SalaryMonthApproval)
class SalaryMonthApprovalAdmin(SalaryAdmin):
    list_display = ('salary_month', 'approved_by', 'created_at', 'reason')
    readonly_fields = ('salary_month', 'approved_by', 'reason', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
