from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db import transaction
from django.utils import timezone

from .models import AccountProfile


class LockoutModelBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(get_user_model().USERNAME_FIELD)
        if username is None or password is None:
            return None

        user_model = get_user_model()
        try:
            user = user_model._default_manager.get_by_natural_key(username)
        except user_model.DoesNotExist:
            user_model().set_password(password)
            return None

        with transaction.atomic():
            profile, _created = AccountProfile.objects.select_for_update().get_or_create(
                user=user,
            )
            now = timezone.now()
            if profile.locked_until and profile.locked_until > now:
                return None
            if profile.locked_until:
                profile.failed_attempts = 0
                profile.locked_until = None

            if user.check_password(password):
                profile.failed_attempts = 0
                profile.locked_until = None
                profile.save(update_fields=('failed_attempts', 'locked_until'))
                return user if self.user_can_authenticate(user) else None

            profile.failed_attempts += 1
            update_fields = ['failed_attempts']
            if profile.failed_attempts >= settings.ACCOUNT_LOCKOUT_ATTEMPTS:
                profile.locked_until = now + timedelta(
                    minutes=settings.ACCOUNT_LOCKOUT_MINUTES,
                )
                update_fields.append('locked_until')
            profile.save(update_fields=update_fields)
        return None
