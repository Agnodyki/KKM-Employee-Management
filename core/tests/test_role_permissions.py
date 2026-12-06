import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import RequestFactory

from core.roles import (
    OFFICER_PERMISSION_LIMITS,
    VIEWER_PERMISSION_LIMITS,
    configure_default_roles,
)


ROLE_ACTIONS = ('view', 'add', 'change', 'delete')


def _matrix_from_permissions(permissions):
    matrix = {action: set() for action in ROLE_ACTIONS}
    for permission in permissions:
        app_label = permission.content_type.app_label
        codename = permission.codename
        action = next(
            (action for action in ROLE_ACTIONS if codename.startswith(f'{action}_')),
            None,
        )
        if action:
            matrix[action].add((app_label, codename[len(action) + 1:]))
    return matrix


def _permission_matrix(group):
    return _matrix_from_permissions(
        group.permissions.select_related('content_type'),
    )


def _expected_matrix(limits):
    matrix = {action: set() for action in ROLE_ACTIONS}
    for (app_label, model_name), actions in limits.items():
        for action in actions:
            matrix[action].add((app_label, model_name))
    return matrix


def _admin_matrix(user):
    request = RequestFactory().get('/admin/')
    request.user = user
    matrix = {action: set() for action in ROLE_ACTIONS}
    for model, model_admin in admin.site._registry.items():
        identity = (model._meta.app_label, model._meta.model_name)
        for action in ROLE_ACTIONS:
            permission_check = getattr(
                model_admin,
                f'has_{action}_permission',
            )
            if permission_check(request):
                matrix[action].add(identity)
    return matrix


@pytest.mark.django_db
def test_default_role_model_permissions_do_not_exceed_blueprint():
    configure_default_roles()
    groups = {
        name: Group.objects.get(name=name)
        for name in ('Admin', 'Officer', 'Viewer', 'Employee')
    }

    admin_permissions = _permission_matrix(groups['Admin'])
    all_permissions = _matrix_from_permissions(
        Permission.objects.select_related('content_type'),
    )
    assert admin_permissions == all_permissions

    for role_name, limits in (
        ('Officer', OFFICER_PERMISSION_LIMITS),
        ('Viewer', VIEWER_PERMISSION_LIMITS),
    ):
        actual = _permission_matrix(groups[role_name])
        expected = _expected_matrix(limits)
        for action in ROLE_ACTIONS:
            assert actual[action] <= expected[action], (
                f'{role_name} has excess {action} permissions: '
                f'{actual[action] - expected[action]}'
            )

    employee_permissions = _permission_matrix(groups['Employee'])
    assert all(not permissions for permissions in employee_permissions.values())

    viewer_permissions = _permission_matrix(groups['Viewer'])
    forbidden_labels = {
        'employee',
        'salary',
        'annual',
        'incometax',
    }
    assert not any(
        app_label in forbidden_labels
        for action_permissions in viewer_permissions.values()
        for app_label, _model_name in action_permissions
    )

    for role_name, limits in (
        ('Officer', OFFICER_PERMISSION_LIMITS),
        ('Viewer', VIEWER_PERMISSION_LIMITS),
        ('Employee', {}),
    ):
        user = get_user_model().objects.create_user(
            username=f'demo-role-{role_name.casefold()}',
            is_staff=True,
        )
        user.groups.add(groups[role_name])
        actual = _admin_matrix(user)
        expected = _expected_matrix(limits)
        for action in ROLE_ACTIONS:
            assert actual[action] <= expected[action], (
                f'{role_name} can {action} extra admin models: '
                f'{actual[action] - expected[action]}'
            )

    viewer = get_user_model().objects.create_user(
        username='demo-role-viewer-sensitive',
        is_staff=True,
    )
    viewer.groups.add(groups['Viewer'])
    viewer_matrix = _admin_matrix(viewer)
    sensitive_models = {
        ('employee', 'employee'),
        ('salary', 'salarymonth'),
        ('salary', 'salaryline'),
        ('incometax', 'employeetaxdeclaration'),
        ('annual', 'annualreport'),
    }
    for action in ROLE_ACTIONS:
        assert not viewer_matrix[action] & sensitive_models
