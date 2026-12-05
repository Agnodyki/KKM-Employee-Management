from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import render
from django.urls import path
from django.utils.html import format_html, format_html_join

from core.models import AuditLog, Module
from salary.models import SalaryMonth

from .forms import DeductionScheduleForm
from .models import DeductionType, EmployeeDeduction, LoanAccount, LoanRecovery
from .reports import deduction_schedule_excel, deduction_schedule_pdf


class DeductionAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return (
            super().has_module_permission(request)
            and Module.objects.filter(app_label='deductions', enabled=True).exists()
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
            app_label='deductions',
            object_id=str(obj.pk),
            details={'changed_fields': list(form.changed_data)},
        )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DeductionType)
class DeductionTypeAdmin(DeductionAdmin):
    change_list_template = 'admin/deductions/deductiontype/change_list.html'
    change_form_template = 'admin/deductions/deductiontype/change_form.html'
    list_display = (
        'code',
        'name',
        'calculation_type',
        'applicable_category',
        'rate_status',
        'effective_from',
        'active',
    )
    list_filter = (
        'active',
        'rate_status',
        'calculation_type',
        'applicable_category',
    )
    search_fields = ('code', 'name')
    ordering = ('order_of_deduction', 'code', '-effective_from')

    def get_urls(self):
        return [
            path(
                'schedule/',
                self.admin_site.admin_view(self.schedule_view),
                name='deductions_deductiontype_schedule',
            ),
        ] + super().get_urls()

    def schedule_view(self, request):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        salary_month_admin = self.admin_site._registry[SalaryMonth]
        if not salary_month_admin.has_view_or_change_permission(request):
            raise PermissionDenied
        form = DeductionScheduleForm(
            request.POST or None,
            initial={'deduction_type': request.GET.get('type')},
        )
        if request.method == 'POST' and form.is_valid():
            deduction_type = form.cleaned_data['deduction_type']
            salary_month = form.cleaned_data['salary_month']
            if not self.has_view_or_change_permission(request, deduction_type):
                self.message_user(
                    request,
                    'You do not have permission to view this deduction type.',
                    messages.ERROR,
                )
            elif not salary_month_admin.has_view_or_change_permission(
                request,
                salary_month,
            ):
                self.message_user(
                    request,
                    'You do not have permission to view deduction schedules.',
                    messages.ERROR,
                )
            else:
                report = (
                    deduction_schedule_excel
                    if form.cleaned_data['output_format'] == 'xlsx'
                    else deduction_schedule_pdf
                )
                try:
                    return report(salary_month, deduction_type)
                except ValidationError as exc:
                    form.add_error(None, '; '.join(exc.messages))
        return render(
            request,
            'admin/deductions/deductiontype/schedule_form.html',
            {
                **self.admin_site.each_context(request),
                'title': 'Deduction remittance schedule',
                'opts': self.model._meta,
                'form': form,
            },
        )


@admin.register(EmployeeDeduction)
class EmployeeDeductionAdmin(DeductionAdmin):
    list_display = (
        'employee',
        'deduction_type',
        'start_month',
        'end_month',
        'status',
        'reference_number',
    )
    list_filter = ('status', 'deduction_type', 'start_month')
    search_fields = (
        'employee__employee_code',
        'employee__name',
        'deduction_type__code',
        'deduction_type__name',
        'reference_number',
    )
    readonly_fields = ('created_at', 'updated_at')


@admin.register(LoanAccount)
class LoanAccountAdmin(DeductionAdmin):
    list_display = (
        'employee',
        'loan_type',
        'sanctioned_amount',
        'installment_amount',
        'recovered_so_far',
        'balance',
        'status',
    )
    list_filter = ('status', 'start_month')
    search_fields = ('employee__employee_code', 'employee__name', 'loan_type')
    readonly_fields = (
        'recovered_so_far',
        'balance',
        'installment_schedule',
        'created_at',
        'updated_at',
    )
    fieldsets = (
        (None, {
            'fields': (
                'employee',
                'loan_type',
                'sanctioned_amount',
                'installment_amount',
                'number_of_installments',
                'start_month',
                'status',
            ),
        }),
        ('Recovery', {'fields': ('recovered_so_far', 'balance')}),
        ('Schedule', {'fields': ('installment_schedule',)}),
        ('Record timestamps', {'fields': ('created_at', 'updated_at')}),
    )

    @admin.display(description='Installment schedule')
    def installment_schedule(self, obj):
        if obj is None:
            return 'Save the loan account to preview its schedule.'
        rows = obj.schedule()
        if not rows:
            return 'No installments remain.'
        schedule = format_html_join(
            '',
            '<li>{}: {} - {}</li>',
            (
                (
                    row['month'].strftime('%B %Y'),
                    f'{row["amount"]:,}',
                    'Recovered' if row['recovered'] else 'Planned',
                )
                for row in rows
            ),
        )
        return format_html('<ul>{}</ul>', schedule)


@admin.register(LoanRecovery)
class LoanRecoveryAdmin(DeductionAdmin):
    list_display = (
        'salary_month',
        'loan_account',
        'amount',
        'balance_before',
        'balance_after',
    )
    list_filter = ('salary_month',)
    readonly_fields = (
        'loan_account',
        'salary_month',
        'salary_line',
        'amount',
        'balance_before',
        'balance_after',
        'created_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
