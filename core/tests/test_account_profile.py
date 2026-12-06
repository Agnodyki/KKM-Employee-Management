import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings

from core.authentication import LockoutModelBackend


@pytest.mark.django_db
def test_creating_user_creates_account_profile():
    user = get_user_model().objects.create_user(username='new-user')

    assert hasattr(user, 'account_profile')
    assert user.account_profile.must_change_password is True


@pytest.mark.django_db
@override_settings(ACCOUNT_LOCKOUT_ATTEMPTS=2, ACCOUNT_LOCKOUT_MINUTES=10)
def test_wrong_passwords_lock_account_until_timeout():
    user = get_user_model().objects.create_user(
        username='lockout-user',
        password='InventedStrongPassword!123',
    )
    backend = LockoutModelBackend()

    assert backend.authenticate(None, 'lockout-user', 'wrong') is None
    assert backend.authenticate(None, 'lockout-user', 'wrong') is None
    user.account_profile.refresh_from_db()
    assert user.account_profile.failed_attempts == 2
    assert user.account_profile.locked_until is not None
    assert backend.authenticate(
        None,
        'lockout-user',
        'InventedStrongPassword!123',
    ) is None


@pytest.mark.django_db
def test_existing_user_without_profile_can_still_log_in():
    user = get_user_model().objects.create_user(
        username='legacy-account',
        password='InventedStrongPassword!123',
    )
    user.account_profile.delete()
    backend = LockoutModelBackend()

    authenticated_user = backend.authenticate(
        None,
        'legacy-account',
        'InventedStrongPassword!123',
    )

    assert authenticated_user == user
    assert authenticated_user.account_profile.must_change_password is False


@pytest.mark.django_db
def test_first_login_requires_password_change():
    user = get_user_model().objects.create_user(
        username='first-login-user',
        password='InventedStrongPassword!123',
        is_staff=True,
    )
    client = Client()
    client.force_login(user)

    response = client.get('/admin/')

    assert response.status_code == 302
    assert response.url == '/accounts/password_change/'
    response = client.post(
        '/accounts/password_change/',
        {
            'old_password': 'InventedStrongPassword!123',
            'new_password1': 'AnotherInventedStrongPassword!456',
            'new_password2': 'AnotherInventedStrongPassword!456',
        },
    )

    assert response.status_code == 302
    user.account_profile.refresh_from_db()
    assert user.account_profile.must_change_password is False
