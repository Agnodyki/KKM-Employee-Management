from datetime import date

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html

from core.models import AuditLog, Module
from core.permissions import can_view_tax_data

from .forms import (
    DeclaredTaxDeductionForm,
    EmployeeTaxDeclarationForm,
    TaxRuleUploadForm,
    TaxYearSelectForm,
)
from .imports import record_tax_import, validate_tax_workbook
from .models import (
    DeclaredTaxDeduction,
    EmployeeTaxDeclaration,
    TaxAgeGroup,
    TaxDeductionRule,
    TaxForm,
    TaxRegime,
    TaxRuleConfiguration,
    TaxRuleImport,
    TaxRuleParameter,
    TaxRuleSet,
    TaxSlab,
    TaxSurcharge,
    TaxYear,
)
from .reports import (
    all_employees_summary_excel,
    tax_statement_excel,
    tax_statement_pdf,
)
from .services import (
    activate_import,
    calculate_regime_tax,
    rollback_tax_rule_set,
    tax_year_report,
)


def _require_tax_access(request):
    if not can_view_tax_data(request.user):
        raise PermissionDenied
    if not Module.objects.filter(app_label='incometax', enabled=True).exists():
        raise PermissionDenied('The Income Tax module is disabled.')


def _active_rule_set(rule_set_payload):
    start = date.fromisoformat(rule_set_payload['start_date'])
    year = TaxYear.objects.filter(start_date=start).first()
    if year is None:
        return None
    return (
        TaxRuleSet.objects.filter(tax_year=year, active=True)
        .order_by('-version')
        .first()
    )


def _normalized(value):
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if value is None:
        return ''
    return str(value)


def _table_preview(new_rows, old_rows, key_fields):
    if new_rows:
        field_names = list(new_rows[0])
    elif old_rows:
        field_names = [
            field
            for field in old_rows[0]
            if field not in {'id', 'rule_set_id'}
        ] if old_rows else []
    else:
        field_names = []
    old_rows = [
        {field: row.get(field) for field in field_names}
        for row in old_rows
    ]
    old_by_key = {
        tuple(_normalized(row[field]) for field in key_fields): row
        for row in old_rows
    }
    new_by_key = {
        tuple(_normalized(row[field]) for field in key_fields): row
        for row in new_rows
    }
    previews = []
    for key, new_row in new_by_key.items():
        old_row = old_by_key.get(key)
        changed_fields = [
            field
            for field, value in new_row.items()
            if old_row is None
            or _normalized(old_row.get(field)) != _normalized(value)
        ]
        previews.append({
            'key': ', '.join(key),
            'old': old_row,
            'new': new_row,
            'changed_fields': changed_fields,
            'kind': 'added' if old_row is None else (
                'changed' if changed_fields else 'unchanged'
            ),
        })
    for key, old_row in old_by_key.items():
        if key not in new_by_key:
            previews.append({
                'key': ', '.join(key),
                'old': old_row,
                'new': None,
                'changed_fields': list(old_row),
                'kind': 'removed',
            })
    return previews


def _preview_tables(payload, active):
    specifications = (
        ('slabs', TaxSlab, ('regime', 'age_group', 'from_amount')),
        ('parameters', TaxRuleParameter, ('code',)),
        ('surcharges', TaxSurcharge, ('regime', 'income_above')),
        ('deductions', TaxDeductionRule, ('code',)),
        ('forms', TaxForm, ('purpose',)),
    )
    tables = []
    for payload_key, model, key_fields in specifications:
        previous = list(
            model.objects.filter(rule_set=active).values()
        ) if active else []
        tables.append({
            'name': payload_key.title(),
            'rows': _table_preview(
                payload[payload_key],
                previous,
                key_fields,
            ),
        })
    return tables


def _metadata_preview(rule_payload, active):
    current = {
        'name': active.name,
        'start_date': active.tax_year.start_date.isoformat(),
        'end_date': active.tax_year.end_date.isoformat(),
        'effective_from': active.effective_from.isoformat(),
        'applicable_act': active.applicable_act,
        'source': active.source,
        'verified_on': active.verified_on.isoformat() if active.verified_on else '',
        'verified_by': active.verified_by,
        'remarks': active.remarks,
    } if active else {}
    return [
        {
            'field': field,
            'old': current.get(field, ''),
            'new': value,
            'changed': _normalized(current.get(field, '')) != _normalized(value),
        }
        for field, value in rule_payload.items()
    ]


def _sample_tax(payload):
    sample_income = 1_500_000
    result = {}
    for regime in (TaxRegime.NEW, TaxRegime.OLD):
        result[regime] = calculate_regime_tax(
            sample_income,
            regime,
            TaxAgeGroup.BELOW_60,
            payload['slabs'],
            payload['parameters'],
            payload['surcharges'],
        )
    return sample_income, result


class TaxModuleAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return (
            can_view_tax_data(request.user)
            and Module.objects.filter(
                app_label='incometax',
                enabled=True,
            ).exists()
            and super().has_module_permission(request)
        )

    def has_view_permission(self, request, obj=None):
        return (
            can_view_tax_data(request.user)
            and Module.objects.filter(
                app_label='incometax',
                enabled=True,
            ).exists()
            and super().has_view_permission(request, obj)
        )


@admin.register(TaxRuleImport)
class TaxRuleImportAdmin(TaxModuleAdmin):
    list_display = (
        'file_name',
        'imported_at',
        'imported_by',
        'status',
        'validation_error_count',
        'preview_link',
    )
    list_filter = ('status', 'imported_at')
    search_fields = ('file_name', 'imported_by__username', 'file_sha256')
    change_list_template = 'admin/incometax/taxruleimport/change_list.html'
    readonly_fields = (
        'file_name',
        'file_sha256',
        'imported_by',
        'imported_at',
        'status',
        'validation_errors',
        'activation_error',
        'download_link',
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
                'upload/',
                self.admin_site.admin_view(self.upload_view),
                name='incometax_taxruleimport_upload',
            ),
            path(
                'blank-template/',
                self.admin_site.admin_view(self.blank_template_view),
                name='incometax_taxruleimport_blank_template',
            ),
            path(
                'preview/<path:object_id>/',
                self.admin_site.admin_view(self.preview_view),
                name='incometax_taxruleimport_preview',
            ),
            path(
                'activate/<path:object_id>/',
                self.admin_site.admin_view(self.activate_view),
                name='incometax_taxruleimport_activate',
            ),
        ]
        return custom + super().get_urls()

    @admin.display(description='Validation errors')
    def validation_error_count(self, obj):
        return len(obj.validation_errors)

    @admin.display(description='Preview')
    def preview_link(self, obj):
        return format_html(
            '<a href="{}">View import</a>',
            reverse('admin:incometax_taxruleimport_preview', args=(obj.pk,)),
        )

    @admin.display(description='Workbook')
    def download_link(self, obj):
        if not obj.file:
            return 'Unavailable'
        return format_html('<a href="{}">Download original workbook</a>', obj.file.url)

    def upload_view(self, request):
        _require_tax_access(request)
        form = TaxRuleUploadForm(request.POST or None, request.FILES or None)
        errors = []
        record = None
        if request.method == 'POST' and form.is_valid():
            upload = form.cleaned_data['workbook']
            payload, errors = validate_tax_workbook(upload)
            record = record_tax_import(upload, request.user, payload, errors)
            if payload is not None:
                return HttpResponseRedirect(
                    reverse(
                        'admin:incometax_taxruleimport_preview',
                        args=(record.pk,),
                    )
                )
            messages.error(
                request,
                f'Import {record.pk} was saved for audit, but no rules were imported.',
            )
        return render(request, 'admin/incometax/taxruleimport/upload.html', {
            **self.admin_site.each_context(request),
            'title': 'Import tax rules',
            'opts': self.model._meta,
            'form': form,
            'errors': errors,
            'record': record,
        })

    def blank_template_view(self, request):
        _require_tax_access(request)
        from .imports import blank_template_response

        return blank_template_response()

    def preview_view(self, request, object_id):
        _require_tax_access(request)
        record = get_object_or_404(TaxRuleImport, pk=object_id)
        if record.status == TaxRuleImport.Status.INVALID:
            return render(request, 'admin/incometax/taxruleimport/preview.html', {
                **self.admin_site.each_context(request),
                'title': 'Tax rules import validation',
                'opts': self.model._meta,
                'record': record,
                'errors': record.validation_errors,
                'is_invalid': True,
            })
        payload = record.validated_data
        active = _active_rule_set(payload['rule_set'])
        sample_income = None
        sample_tax = {}
        sample_error = ''
        try:
            sample_income, sample_tax = _sample_tax(payload)
        except ValidationError as exc:
            sample_error = '; '.join(exc.messages)
        return render(request, 'admin/incometax/taxruleimport/preview.html', {
            **self.admin_site.each_context(request),
            'title': 'Preview tax rules import',
            'opts': self.model._meta,
            'record': record,
            'payload': payload,
            'active': active,
            'metadata_differences': _metadata_preview(
                payload['rule_set'],
                active,
            ),
            'tables': _preview_tables(payload, active),
            'sample_income': sample_income,
            'sample_tax': sample_tax,
            'sample_error': sample_error,
            'can_activate': record.status == TaxRuleImport.Status.PREVIEWED,
            'is_invalid': False,
        })

    def activate_view(self, request, object_id):
        _require_tax_access(request)
        record = get_object_or_404(TaxRuleImport, pk=object_id)
        if request.method != 'POST':
            return render(
                request,
                'admin/incometax/taxruleimport/confirm_activate.html',
                {
                    **self.admin_site.each_context(request),
                    'title': 'Activate tax rules',
                    'opts': self.model._meta,
                    'record': record,
                },
            )
        try:
            rule_set = activate_import(record, request.user)
        except ValidationError as exc:
            message = '; '.join(exc.messages)
            TaxRuleImport.objects.filter(pk=record.pk).update(
                status=TaxRuleImport.Status.ACTIVATION_REFUSED,
                activation_error=message,
            )
            AuditLog.objects.create(
                actor=request.user,
                action='taxrules.activation_refused',
                app_label='incometax',
                object_id=str(record.pk),
                details={'reason': message},
            )
            self.message_user(request, message, messages.ERROR)
            return HttpResponseRedirect(
                reverse('admin:incometax_taxruleimport_preview', args=(record.pk,))
            )
        self.message_user(
            request,
            f'{rule_set.name} version {rule_set.version} is now active.',
            messages.SUCCESS,
        )
        return HttpResponseRedirect(
            reverse('admin:incometax_taxruleset_change', args=(rule_set.pk,))
        )


@admin.register(TaxRuleSet)
class TaxRuleSetAdmin(TaxModuleAdmin):
    list_display = (
        'tax_year',
        'name',
        'version',
        'effective_from',
        'active',
        'verified_on',
        'verified_by',
    )
    list_filter = ('tax_year', 'active')
    readonly_fields = (
        'tax_year',
        'name',
        'version',
        'effective_from',
        'applicable_act',
        'source',
        'verified_on',
        'verified_by',
        'remarks',
        'active',
        'source_import',
        'created_at',
        'rollback_link',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        custom = [
            path(
                '<path:object_id>/rollback/',
                self.admin_site.admin_view(self.rollback_view),
                name='incometax_taxruleset_rollback',
            ),
        ]
        return custom + super().get_urls()

    @admin.display(description='Previous version')
    def rollback_link(self, obj):
        latest_active = (
            TaxRuleSet.objects.filter(tax_year=obj.tax_year, active=True)
            .order_by('-version')
            .first()
        )
        previous_exists = TaxRuleSet.objects.filter(
            tax_year=obj.tax_year,
            version__lt=obj.version,
        ).exists()
        if not obj.active or latest_active is None or latest_active.pk != obj.pk:
            return 'Rollback is available only on the latest active version.'
        if not previous_exists:
            return 'There is no previous version to restore.'
        return format_html(
            '<a href="{}">Rollback to previous version</a>',
            reverse('admin:incometax_taxruleset_rollback', args=(obj.pk,)),
        )

    def rollback_view(self, request, object_id):
        _require_tax_access(request)
        rule_set = get_object_or_404(TaxRuleSet, pk=object_id)
        if request.method == 'POST':
            try:
                previous = rollback_tax_rule_set(rule_set, request.user)
            except ValidationError as exc:
                self.message_user(request, '; '.join(exc.messages), messages.ERROR)
            else:
                self.message_user(
                    request,
                    f'Restored {previous.name} version {previous.version}.',
                    messages.SUCCESS,
                )
            return HttpResponseRedirect(
                reverse('admin:incometax_taxruleset_change', args=(rule_set.pk,))
            )
        return render(request, 'admin/incometax/taxruleimport/confirm_rollback.html', {
            **self.admin_site.each_context(request),
            'title': 'Rollback tax rules',
            'opts': self.model._meta,
            'rule_set': rule_set,
        })


class TaxRuleRowAdmin(TaxModuleAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)


@admin.register(TaxSlab)
class TaxSlabAdmin(TaxRuleRowAdmin):
    list_display = ('rule_set', 'regime', 'age_group', 'from_amount', 'to_amount', 'rate', 'status')
    list_filter = ('rule_set__tax_year', 'regime', 'age_group', 'status')


@admin.register(TaxRuleParameter)
class TaxRuleParameterAdmin(TaxRuleRowAdmin):
    list_display = ('rule_set', 'code', 'regime', 'numeric_value', 'unit', 'status')
    list_filter = ('rule_set__tax_year', 'regime', 'status')
    search_fields = ('code', 'description')


@admin.register(TaxSurcharge)
class TaxSurchargeAdmin(TaxRuleRowAdmin):
    list_display = ('rule_set', 'regime', 'income_above', 'rate', 'status')
    list_filter = ('rule_set__tax_year', 'regime', 'status')


@admin.register(TaxDeductionRule)
class TaxDeductionRuleAdmin(TaxRuleRowAdmin):
    list_display = ('rule_set', 'code', 'name', 'allowed_old', 'allowed_new', 'status')
    list_filter = ('rule_set__tax_year', 'allowed_old', 'allowed_new', 'status')
    search_fields = ('code', 'name')


@admin.register(TaxForm)
class TaxFormAdmin(TaxRuleRowAdmin):
    list_display = ('rule_set', 'purpose', 'current_name', 'applies_from', 'status')
    list_filter = ('rule_set__tax_year', 'status')
    search_fields = ('purpose', 'current_name')


@admin.register(TaxYear)
class TaxYearAdmin(TaxModuleAdmin):
    list_display = ('name', 'start_date', 'end_date')
    readonly_fields = ('name', 'start_date', 'end_date')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return self.has_view_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TaxRuleConfiguration)
class TaxRuleConfigurationAdmin(TaxModuleAdmin):
    list_display = ('require_verified_activation', 'institution_tan')

    def has_add_permission(self, request):
        return (
            self.has_view_permission(request)
            and not TaxRuleConfiguration.objects.filter(pk=1).exists()
        )

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        AuditLog.objects.create(
            actor=request.user,
            action='taxrules.configuration.changed',
            app_label='incometax',
            object_id=str(obj.pk),
            details={'changed_fields': form.changed_data},
        )


class DeclaredTaxDeductionInline(admin.TabularInline):
    model = DeclaredTaxDeduction
    form = DeclaredTaxDeductionForm
    extra = 1
    fields = ('code', 'amount', 'details')


@admin.register(EmployeeTaxDeclaration)
class EmployeeTaxDeclarationAdmin(TaxModuleAdmin):
    form = EmployeeTaxDeclarationForm
    inlines = (DeclaredTaxDeductionInline,)
    list_display = (
        'employee',
        'tax_year',
        'chosen_regime',
        'age_group',
        'updated_at',
        'statement_links',
    )
    list_filter = ('tax_year', 'chosen_regime', 'age_group')
    search_fields = ('employee__employee_code', 'employee__name', 'employee__pan')
    change_list_template = 'admin/incometax/employeetaxdeclaration/change_list.html'
    readonly_fields = ('created_at', 'updated_at')
    fieldsets = (
        ('Employee and year', {
            'fields': ('employee', 'tax_year', 'chosen_regime', 'age_group'),
        }),
        ('Declaration', {
            'fields': (
                'other_income',
                'rent_paid',
                'employer_nps_category',
                'remarks',
            ),
        }),
        ('Record dates', {'fields': ('created_at', 'updated_at')}),
    )

    def has_add_permission(self, request):
        return self.has_view_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Statements')
    def statement_links(self, obj):
        return format_html(
            '<a href="{}">PDF</a> | <a href="{}">Excel</a>',
            reverse(
                'admin:incometax_employeetaxdeclaration_statement',
                args=(obj.employee_id, obj.tax_year_id, 'pdf'),
            ),
            reverse(
                'admin:incometax_employeetaxdeclaration_statement',
                args=(obj.employee_id, obj.tax_year_id, 'xlsx'),
            ),
        )

    def get_urls(self):
        custom = [
            path(
                'statement/<int:employee_id>/<int:tax_year_id>/<str:format_name>/',
                self.admin_site.admin_view(self.statement_view),
                name='incometax_employeetaxdeclaration_statement',
            ),
            path(
                'all-employees-summary/',
                self.admin_site.admin_view(self.all_employees_summary_view),
                name='incometax_employeetaxdeclaration_summary',
            ),
        ]
        return custom + super().get_urls()

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        AuditLog.objects.create(
            actor=request.user,
            action=(
                'taxdeclaration.updated' if change
                else 'taxdeclaration.created'
            ),
            app_label='incometax',
            object_id=str(obj.pk),
            details={
                'employee_id': obj.employee_id,
                'tax_year_id': obj.tax_year_id,
                'changed_fields': form.changed_data,
            },
        )

    def save_formset(self, request, form, formset, change):
        instances = formset.save(commit=False)
        for obj in formset.deleted_objects:
            AuditLog.objects.create(
                actor=request.user,
                action='taxdeclaration.deduction.deleted',
                app_label='incometax',
                object_id=str(obj.pk),
                details={'code': obj.code, 'amount': obj.amount},
            )
            obj.delete()
        for obj in instances:
            is_new = obj.pk is None
            obj.declaration = form.instance
            obj.full_clean()
            obj.save()
            AuditLog.objects.create(
                actor=request.user,
                action=(
                    'taxdeclaration.deduction.created' if is_new
                    else 'taxdeclaration.deduction.updated'
                ),
                app_label='incometax',
                object_id=str(obj.pk),
                details={
                    'declaration_id': obj.declaration_id,
                    'code': obj.code,
                    'amount': obj.amount,
                },
            )
        formset.save_m2m()

    def statement_view(self, request, employee_id, tax_year_id, format_name):
        _require_tax_access(request)
        if format_name not in {'pdf', 'xlsx'}:
            raise PermissionDenied('Unsupported statement format.')
        declaration = get_object_or_404(
            EmployeeTaxDeclaration.objects.select_related(
                'employee',
                'tax_year',
            ),
            employee_id=employee_id,
            tax_year_id=tax_year_id,
        )
        try:
            report = tax_year_report(
                declaration.employee,
                declaration.tax_year,
            )
        except ValidationError as exc:
            self.message_user(request, '; '.join(exc.messages), messages.ERROR)
            return HttpResponseRedirect(
                reverse(
                    'admin:incometax_employeetaxdeclaration_change',
                    args=(declaration.pk,),
                )
            )
        return (
            tax_statement_pdf(report)
            if format_name == 'pdf'
            else tax_statement_excel(report)
        )

    def all_employees_summary_view(self, request):
        _require_tax_access(request)
        form = TaxYearSelectForm(request.GET or None)
        if request.GET and form.is_valid():
            try:
                return all_employees_summary_excel(
                    form.cleaned_data['tax_year'],
                )
            except ValidationError as exc:
                form.add_error(None, '; '.join(exc.messages))
        return render(
            request,
            'admin/incometax/employeetaxdeclaration/summary.html',
            {
                **self.admin_site.each_context(request),
                'title': 'All-employees tax summary',
                'opts': self.model._meta,
                'form': form,
            },
        )
