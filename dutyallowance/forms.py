from django import forms


class DutyTypeImportForm(forms.Form):
    workbook = forms.FileField(
        help_text='Upload an .xlsx workbook with one "Duty Types" sheet.',
    )

    def clean_workbook(self):
        workbook = self.cleaned_data['workbook']
        if not workbook.name.lower().endswith('.xlsx'):
            raise forms.ValidationError('Upload an .xlsx workbook.')
        if workbook.size > 5 * 1024 * 1024:
            raise forms.ValidationError('Workbook must be 5 MB or smaller.')
        return workbook
