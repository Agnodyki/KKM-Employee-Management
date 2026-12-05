import pytest
from django.contrib.auth import get_user_model


@pytest.mark.django_db
def test_creating_user_creates_account_profile():
    user = get_user_model().objects.create_user(username='new-user')

    assert hasattr(user, 'account_profile')
    assert user.account_profile.must_change_password is False
