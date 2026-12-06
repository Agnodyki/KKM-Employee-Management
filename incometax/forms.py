from django import forms
from django.core.exceptions import ValidationError

from employee.models import Employee

from .models import (
    DeclaredTaxDeduction,
    EmployeeTaxDeclaration,
    TaxRuleSet,
    TaxYear,
)


class TaxRuleUploadForm(forms.Form):
    workbook = forms.FileField(label='Tax rules Excel workbook')


class EmployeeTaxDeclarationForm(forms.ModelForm):
    class Meta:
        model = EmployeeTaxDeclaration
        fields = (
            'employee',
            'tax_year',
            'chosen_regime',
            'age_group',
            'other_income',
            'rent_paid',
            'employer_nps_category',
            'remarks',
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['employee'].queryset = Employee.objects.select_related(
            'designation',
        ).order_by('employee_code')


class DeclaredTaxDeductionForm(forms.ModelForm):
    class Meta:
        model = DeclaredTaxDeduction
        fields = ('code', 'amount', 'details')

    def clean_code(self):
        code = self.cleaned_data['code'].strip()
        declaration = self.instance.declaration
        rule_set = TaxRuleSet.objects.filter(
            tax_year=declaration.tax_year,
            active=True,
        ).first()
        if rule_set is None:
            raise ValidationError(
                'There is no active tax rule set for this declaration year.'
            )
        if not rule_set.deductions.filter(code=code).exists():
            raise ValidationError(
                'Select a deduction code in the active rule set.'
            )
        return code


class TaxYearSelectForm(forms.Form):
    tax_year = forms.ModelChoiceField(
        queryset=TaxYear.objects.none(),
        required=True,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tax_year'].queryset = TaxYear.objects.order_by('-start_date')
