from django import forms

from .models import SalaryConfiguration


class AmendmentApprovalForm(forms.Form):
    reason = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 4}),
        help_text='Explain why the locked salary month must be changed.',
    )


class SalaryTemplateConfigurationForm(forms.ModelForm):
    class Meta:
        model = SalaryConfiguration
        fields = (
            'institution_name',
            'institution_address',
            'logo',
            'salary_slip_title',
            'annual_report_title',
            'report_footer',
            'payslip_layout',
        )
        widgets = {
            'institution_address': forms.Textarea(attrs={'rows': 4}),
            'report_footer': forms.TextInput(attrs={'placeholder': 'Optional footer text'}),
        }
