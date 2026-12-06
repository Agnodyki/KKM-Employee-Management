from django import forms

from payscale.models import PayScaleVersion


class IncrementRuleImportForm(forms.Form):
    workbook = forms.FileField(
        help_text='Upload an .xlsx workbook with one "Increment Rules" sheet.',
    )

    def clean_workbook(self):
        workbook = self.cleaned_data['workbook']
        if not workbook.name.lower().endswith('.xlsx'):
            raise forms.ValidationError('Upload an .xlsx workbook.')
        if workbook.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Workbook must be 5 MB or smaller.')
        return workbook


class CASRuleImportForm(forms.Form):
    scale_version = forms.ModelChoiceField(
        queryset=PayScaleVersion.objects.all(),
        label='Pay scale version',
    )
    workbook = forms.FileField(
        help_text='Upload an .xlsx workbook with one "CAS Rules" sheet.',
    )

    def clean_workbook(self):
        workbook = self.cleaned_data['workbook']
        if not workbook.name.lower().endswith('.xlsx'):
            raise forms.ValidationError('Upload an .xlsx workbook.')
        if workbook.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Workbook must be 5 MB or smaller.')
        return workbook


class IncrementMonthForm(forms.Form):
    month = forms.DateField(
        input_formats=('%d/%m/%Y', '%Y-%m-%d'),
        help_text='Enter the first day of the month, for example 01/07/2026.',
        widget=forms.DateInput(
            format='%d/%m/%Y',
            attrs={'class': 'kkm-date-input', 'placeholder': 'DD/MM/YYYY', 'inputmode': 'numeric'},
        ),
    )

    def clean_month(self):
        month = self.cleaned_data['month']
        if month.day != 1:
            raise forms.ValidationError('Select the first day of a month.')
        return month


class CASPromotionForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=None)
    designation = forms.ModelChoiceField(queryset=None)
    pay_level = forms.ModelChoiceField(queryset=None)
    pay_matrix = forms.ModelChoiceField(queryset=None)
    effective_date = forms.DateField(
        input_formats=('%d/%m/%Y', '%Y-%m-%d'),
        widget=forms.DateInput(format='%d/%m/%Y', attrs={'class': 'kkm-date-input', 'placeholder': 'DD/MM/YYYY', 'inputmode': 'numeric'}),
    )
    qualification_category = forms.ChoiceField(choices=())
    order_reference = forms.CharField(max_length=180)

    def __init__(self, *args, **kwargs):
        from employee.models import Employee
        from payscale.models import Designation, PayLevel, PayMatrix
        from .models import QualificationCategory

        super().__init__(*args, **kwargs)
        self.fields['employee'].queryset = Employee.objects.all()
        self.fields['designation'].queryset = Designation.objects.all()
        self.fields['pay_level'].queryset = PayLevel.objects.select_related(
            'scale_version'
        )
        self.fields['pay_matrix'].queryset = PayMatrix.objects.select_related(
            'level'
        )
        self.fields['qualification_category'].choices = (
            QualificationCategory.choices
        )


class AdvanceIncrementForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=None)
    qualification_category = forms.ChoiceField(choices=())
    effective_date = forms.DateField(
        input_formats=('%d/%m/%Y', '%Y-%m-%d'),
        widget=forms.DateInput(format='%d/%m/%Y', attrs={'class': 'kkm-date-input', 'placeholder': 'DD/MM/YYYY', 'inputmode': 'numeric'}),
    )

    def __init__(self, *args, **kwargs):
        from employee.models import Employee
        from .models import AdvanceQualificationCategory

        super().__init__(*args, **kwargs)
        self.fields['employee'].queryset = Employee.objects.all()
        self.fields['qualification_category'].choices = (
            AdvanceQualificationCategory.choices
        )
