from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

from payscale.models import Designation, PayLevel

from .models import AccountProfile


class ProfileOptionSelect(forms.Select):
    metadata = {}

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        details = self.metadata.get(str(value))
        if details:
            option['attrs'].update({f'data-{key}': value for key, value in details.items()})
        return option


class UserCreationProfileForm(UserCreationForm):
    first_name = forms.CharField(label='First name', max_length=150)
    last_name = forms.CharField(label='Last name', max_length=150, required=False)
    email = forms.EmailField(label='Email address', required=False)
    staff_type = forms.ChoiceField(
        label='Staff type',
        choices=(
            (AccountProfile.StaffType.TEACHER, 'Teacher'),
            (AccountProfile.StaffType.MINISTERIAL, 'Ministerial staff'),
        ),
        widget=forms.RadioSelect,
        help_text='Choose the employee category first; the pay details below will be checked against it.',
    )
    pay_scheme = forms.ChoiceField(
        label='Pay scale',
        choices=AccountProfile.PayScheme.choices,
        widget=forms.RadioSelect,
    )
    pay_level = forms.ModelChoiceField(
        label='Pay level',
        queryset=PayLevel.objects.select_related('scale_version').all(),
        empty_label='Select a pay level',
        help_text='For UGC teachers, choose the applicable academic level (10, 11, 12, and so on).',
    )
    designation = forms.ModelChoiceField(
        label='Designation',
        queryset=Designation.objects.filter(is_active=True).select_related(
            'pay_level__scale_version'
        ),
        empty_label='Select a designation',
        help_text='Examples include Assistant Professor and Associate Professor.',
    )

    class Meta:
        model = get_user_model()
        fields = (
            'username', 'first_name', 'last_name', 'email', 'password1', 'password2',
            'staff_type', 'pay_scheme', 'pay_level', 'designation',
        )

    def clean(self):
        cleaned = super().clean()
        staff_type = cleaned.get('staff_type')
        pay_scheme = cleaned.get('pay_scheme')
        pay_level = cleaned.get('pay_level')
        designation = cleaned.get('designation')
        if pay_level and pay_level.scale_version.scheme != pay_scheme:
            self.add_error('pay_level', 'Choose a pay level from the selected pay scale.')
        expected_category = {
            AccountProfile.StaffType.TEACHER: 'teaching',
            AccountProfile.StaffType.MINISTERIAL: 'ministerial',
        }.get(staff_type)
        if designation and designation.category != expected_category:
            self.add_error('designation', 'Choose a designation for the selected staff type.')
        if pay_level and designation and designation.pay_level_id != pay_level.pk:
            self.add_error('designation', 'Designation and pay level must match.')
        return cleaned

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['pay_level'].label_from_instance = (
            lambda level: f'Level {level.level_code} — {level.name} ({level.scale_version.get_scheme_display()})'
        )
        self.fields['pay_level'].widget = ProfileOptionSelect(
            attrs={'class': 'kkm-profile-select'},
        )
        self.fields['pay_level'].widget.choices = self.fields['pay_level'].choices
        self.fields['pay_level'].widget.metadata = {
            str(level.pk): {
                'scheme': level.scale_version.scheme,
                'level-code': level.level_code,
            }
            for level in self.fields['pay_level'].queryset
        }
        self.fields['designation'].widget = ProfileOptionSelect(
            attrs={'class': 'kkm-profile-select'},
        )
        self.fields['designation'].widget.choices = self.fields['designation'].choices
        self.fields['designation'].widget.metadata = {
            str(item.pk): {
                'category': 'teaching' if item.category == 'teaching' else 'ministerial',
                'level': item.pay_level.level_code if item.pay_level_id else '',
            }
            for item in self.fields['designation'].queryset
        }

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            profile = user.account_profile
            profile.staff_type = self.cleaned_data['staff_type']
            profile.pay_scheme = self.cleaned_data['pay_scheme']
            profile.pay_level_code = self.cleaned_data['pay_level'].level_code
            profile.designation_name = self.cleaned_data['designation'].name
            profile.save(update_fields=('staff_type', 'pay_scheme', 'pay_level_code', 'designation_name'))
            if profile.staff_type == AccountProfile.StaffType.TEACHER:
                from django.contrib.auth.models import Group
                teachers, _created = Group.objects.get_or_create(name='Teachers')
                user.groups.add(teachers)
        return user
