from django import forms

from salary.models import SalaryMonth

from .models import DeductionType


class DeductionScheduleForm(forms.Form):
    salary_month = forms.ModelChoiceField(
        queryset=SalaryMonth.objects.filter(
            status__in=(SalaryMonth.Status.PROCESSED, SalaryMonth.Status.LOCKED),
        ).order_by('-month'),
    )
    deduction_type = forms.ModelChoiceField(
        queryset=DeductionType.objects.order_by('code', '-effective_from'),
    )
    output_format = forms.ChoiceField(
        choices=(('xlsx', 'Excel'), ('pdf', 'PDF')),
    )
