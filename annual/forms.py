import calendar
from datetime import date

from django import forms

from employee.models import Employee


def current_tax_year_start(today=None):
    today = today or date.today()
    year = today.year if today.month >= 4 else today.year - 1
    return date(year, 4, 1)


class AnnualReportForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.all())
    tax_year_start = forms.DateField(
        input_formats=('%d/%m/%Y', '%Y-%m-%d'),
        help_text='Enter the first day of the tax year, for example 01/04/2026.',
        widget=forms.DateInput(
            format='%d/%m/%Y',
            attrs={'class': 'kkm-date-input', 'placeholder': 'DD/MM/YYYY', 'inputmode': 'numeric'},
        ),
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('initial', {'tax_year_start': current_tax_year_start()})
        super().__init__(*args, **kwargs)

    def clean_tax_year_start(self):
        value = self.cleaned_data['tax_year_start']
        if (value.month, value.day) != (4, 1):
            raise forms.ValidationError('Tax year must start on 1 April.')
        return value
