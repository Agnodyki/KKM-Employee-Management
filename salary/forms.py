from django import forms


class AmendmentApprovalForm(forms.Form):
    reason = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 4}),
        help_text='Explain why the locked salary month must be changed.',
    )
