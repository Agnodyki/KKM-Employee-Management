from django.contrib import admin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import render
from django.urls import path

from core.models import Module
from core.permissions import can_view_tax_data

from .forms import AnnualReportForm
from .models import AnnualReport
from .reports import annual_consolidated_pdf, annual_grid_excel
from .services import employee_annual_summary


@admin.register(AnnualReport)
class AnnualReportAdmin(admin.ModelAdmin):
    def annual_enabled(self):
        return Module.objects.filter(app_label='annual', enabled=True).exists()

    def has_module_permission(self, request):
        return (
            self.annual_enabled()
            and can_view_tax_data(request.user)
            and super().has_module_permission(request)
        )

    def has_view_permission(self, request, obj=None):
        return (
            self.annual_enabled()
            and can_view_tax_data(request.user)
            and super().has_view_permission(request, obj)
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        custom = [
            path(
                'export/',
                self.admin_site.admin_view(self.export_view),
                name='annual_annualreport_export',
            ),
            path(
                'consolidated.pdf',
                self.admin_site.admin_view(self.consolidated_view),
                name='annual_annualreport_consolidated',
            ),
        ]
        return custom + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        if not self.has_module_permission(request):
            raise PermissionDenied
        form = AnnualReportForm(request.GET or None)
        summary = None
        if request.GET and form.is_valid():
            try:
                summary = employee_annual_summary(
                    form.cleaned_data['employee'],
                    form.cleaned_data['tax_year_start'],
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
        return render(request, 'admin/annual/annualreport/change_list.html', {
            **self.admin_site.each_context(request),
            'title': 'Annual salary grid',
            'opts': self.model._meta,
            'form': form,
            'summary': summary,
        })

    def export_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        form = AnnualReportForm(request.GET or None)
        if not form.is_valid():
            raise ValidationError('Select an employee and a valid tax year.')
        return annual_grid_excel(
            form.cleaned_data['employee'],
            form.cleaned_data['tax_year_start'],
        )

    def consolidated_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        form = AnnualReportForm(request.GET or None)
        if not form.is_valid():
            raise ValidationError('Select a valid tax year before exporting.')
        return annual_consolidated_pdf(form.cleaned_data['tax_year_start'])
