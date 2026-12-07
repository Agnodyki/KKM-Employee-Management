from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Module(models.Model):
    name = models.CharField(max_length=100, unique=True)
    app_label = models.CharField(max_length=100, unique=True)
    enabled = models.BooleanField(default=True)
    depends_on = models.JSONField(default=list, blank=True)
    sort_order = models.PositiveIntegerField(default=100)
    is_core = models.BooleanField(default=False)
    disabled_message = models.CharField(
        max_length=255,
        default='This module is disabled',
    )

    class Meta:
        ordering = ('sort_order', 'name')

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.is_core and not self.enabled:
            raise ValidationError('Core modules cannot be switched off.')

    def can_enable(self):
        missing = [
            app_label
            for app_label in self.depends_on
            if not Module.objects.filter(app_label=app_label, enabled=True).exists()
        ]
        return not missing, missing

    def can_disable(self):
        active_dependants = [
            module.app_label
            for module in Module.objects.filter(enabled=True)
            if self.app_label in module.depends_on
        ]
        return not active_dependants, active_dependants


class AuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='audit_actions',
    )
    action = models.CharField(max_length=100)
    app_label = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=100, blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)

    def __str__(self):
        return f'{self.actor_id}: {self.action}'


class AccountProfile(models.Model):
    class StaffType(models.TextChoices):
        TEACHER = 'teacher', 'Teacher'
        MINISTERIAL = 'ministerial', 'Ministerial staff'

    class PayScheme(models.TextChoices):
        UGC = 'ugc_teaching', 'UGC scale'
        STATE = 'kerala_state', 'Kerala State scale'

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='account_profile',
    )
    must_change_password = models.BooleanField(default=False)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    staff_type = models.CharField(max_length=20, choices=StaffType.choices, default=StaffType.MINISTERIAL)
    pay_scheme = models.CharField(max_length=30, choices=PayScheme.choices, default=PayScheme.STATE)
    pay_level_code = models.CharField(max_length=30, blank=True)
    designation_name = models.CharField(max_length=160, blank=True)

    def __str__(self):
        return f'Account profile: {self.user.get_username()}'
