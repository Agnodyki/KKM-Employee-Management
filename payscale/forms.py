from django import forms

from .models import PayScaleVersion


class PayMatrixImportForm(forms.Form):
    scale_version = forms.ModelChoiceField(
        queryset=PayScaleVersion.objects.all(),
        label='Pay scale version',
    )
    workbook = forms.FileField(
        help_text=(
            'Upload an .xlsx file with one "Pay Matrix" sheet and columns: '
            'Level Code, Cell Number, Basic Pay, Verification Status.'
        ),
    )

    def clean_workbook(self):
        workbook = self.cleaned_data['workbook']
        if not workbook.name.lower().endswith('.xlsx'):
            raise forms.ValidationError('Upload an .xlsx workbook.')
        if workbook.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Workbook must be 5 MB or smaller.')
        return workbook
