from django import forms
from django.db import models

from employee.models import Employee

from .models import (
    LeaveApplication,
    LeaveCreditRun,
    LeaveRuleSet,
    LeaveType,
    RuleStatus,
)


DATE_WIDGET = forms.DateInput(
    format='%d/%m/%Y',
    attrs={'class': 'kkm-date-input', 'placeholder': 'DD/MM/YYYY', 'inputmode': 'numeric'},
)


class LeaveTypeAdminForm(forms.ModelForm):
    class Meta:
        model = LeaveType
        fields = '__all__'

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('status') == RuleStatus.CONFIRMED:
            if not cleaned.get('applicable_categories'):
                self.add_error(
                    'applicable_categories',
                    'Select at least one applicable employee category.',
                )
            if cleaned.get('all_sexes') is False and not cleaned.get(
                'applicable_sexes',
            ):
                self.add_error(
                    'applicable_sexes',
                    'Select at least one applicable sex or choose all sexes.',
                )
        return cleaned


class LeaveRuleImportForm(forms.Form):
    rule_set = forms.ModelChoiceField(
        queryset=LeaveRuleSet.objects.filter(status=RuleStatus.CONFIRMED),
        label='Confirmed rule set',
    )
    workbook = forms.FileField(
        help_text=(
            'Upload an .xlsx workbook with one "Leave Rules" sheet and the '
            'documented rule columns.'
        ),
    )

    def clean_workbook(self):
        workbook = self.cleaned_data['workbook']
        if not workbook.name.lower().endswith('.xlsx'):
            raise forms.ValidationError('Upload an .xlsx workbook.')
        if workbook.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Workbook must be 5 MB or smaller.')
        return workbook


class LeaveWorkflowForm(forms.Form):
    action = forms.ChoiceField(label='Workflow action')
    override_reason = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 4}),
        help_text='Required if the sanctioning authority approves rule violations.',
    )
    approved_to_date = forms.DateField(
        required=False,
        input_formats=('%d/%m/%Y', '%Y-%m-%d'),
        widget=DATE_WIDGET,
        help_text='Optional shorter end date when sanctioning fewer days.',
    )

    def __init__(self, *args, application, **kwargs):
        super().__init__(*args, **kwargs)
        choices = {
            LeaveApplication.Status.APPLIED: (
                (LeaveApplication.Status.RECOMMENDED, 'Recommend'),
                (LeaveApplication.Status.REJECTED, 'Reject'),
                (LeaveApplication.Status.CANCELLED, 'Cancel'),
            ),
            LeaveApplication.Status.RECOMMENDED: (
                (LeaveApplication.Status.SANCTIONED, 'Sanction'),
                (LeaveApplication.Status.REJECTED, 'Reject'),
                (LeaveApplication.Status.CANCELLED, 'Cancel'),
            ),
            LeaveApplication.Status.SANCTIONED: (
                (LeaveApplication.Status.CANCELLED, 'Cancel'),
            ),
        }.get(application.status, ())
        self.fields['action'].choices = choices


class LeavePeriodForm(forms.Form):
    period_start = forms.DateField(input_formats=('%d/%m/%Y', '%Y-%m-%d'), widget=DATE_WIDGET)
    period_end = forms.DateField(input_formats=('%d/%m/%Y', '%Y-%m-%d'), widget=DATE_WIDGET)
    kind = forms.ChoiceField(choices=LeaveCreditRun.Kind.choices)

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get('period_start')
        end = cleaned.get('period_end')
        if start and end and end < start:
            self.add_error('period_end', 'End date cannot be before start date.')
        return cleaned


class LeaveReportForm(forms.Form):
    class ReportType(models.TextChoices):
        REGISTER = 'register', 'Leave register'
        BALANCE = 'balance', 'Employee balance statement'
        MONTH_SUMMARY = 'month_summary', 'Month-wise leave summary'

    report_type = forms.ChoiceField(choices=ReportType.choices)
    employee = forms.ModelChoiceField(
        queryset=Employee.objects.all(),
        required=False,
    )
    from_date = forms.DateField(required=False, input_formats=('%d/%m/%Y', '%Y-%m-%d'), widget=DATE_WIDGET)
    to_date = forms.DateField(required=False, input_formats=('%d/%m/%Y', '%Y-%m-%d'), widget=DATE_WIDGET)

    def clean(self):
        cleaned = super().clean()
        report_type = cleaned.get('report_type')
        if report_type == self.ReportType.BALANCE and not cleaned.get('employee'):
            self.add_error('employee', 'Select an employee for the balance statement.')
        if report_type == self.ReportType.MONTH_SUMMARY and (
            not cleaned.get('from_date') or not cleaned.get('to_date')
        ):
            self.add_error(
                'from_date',
                'Select both dates for the month-wise summary.',
            )
        start = cleaned.get('from_date')
        end = cleaned.get('to_date')
        if start and end and end < start:
            self.add_error('to_date', 'End date cannot be before start date.')
        return cleaned
