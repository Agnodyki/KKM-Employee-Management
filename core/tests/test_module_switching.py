import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from core.models import AuditLog, Module
from core.services import set_module_enabled


@pytest.mark.django_db
def test_core_module_cannot_be_disabled():
    actor = get_user_model().objects.create_user(username='admin')
    module = Module.objects.get(app_label='core')

    with pytest.raises(ValidationError):
        set_module_enabled(module, False, actor)

    module.refresh_from_db()
    assert module.enabled is True
    assert not AuditLog.objects.filter(app_label='core').exists()


@pytest.mark.django_db
def test_module_cannot_be_enabled_when_dependency_is_off():
    actor = get_user_model().objects.create_user(username='admin')
    employee = Module.objects.get(app_label='employee')
    employee.enabled = False
    employee.save(update_fields=('enabled',))
    payscale = Module.objects.get(app_label='payscale')
    payscale.enabled = False
    payscale.save(update_fields=('enabled',))

    with pytest.raises(ValidationError, match='employee'):
        set_module_enabled(payscale, True, actor)

    employee.refresh_from_db()
    payscale.refresh_from_db()
    assert employee.enabled is False
    assert payscale.enabled is False


@pytest.mark.django_db
def test_module_cannot_be_disabled_while_dependant_is_active():
    actor = get_user_model().objects.create_user(username='admin')
    employee = Module.objects.get(app_label='employee')
    employee.enabled = True
    employee.is_core = False
    employee.save(update_fields=('enabled', 'is_core'))
    leave = Module.objects.get(app_label='leave')
    leave.enabled = True
    leave.save(update_fields=('enabled',))

    with pytest.raises(ValidationError, match='leave'):
        set_module_enabled(employee, False, actor)

    employee.refresh_from_db()
    leave.refresh_from_db()
    assert employee.enabled is True
    assert leave.enabled is True


@pytest.mark.django_db
def test_disabling_module_keeps_data_and_writes_audit_log():
    actor = get_user_model().objects.create_user(username='admin')
    leave = Module.objects.get(app_label='leave')
    leave.enabled = True
    leave.save(update_fields=('enabled',))

    set_module_enabled(leave, False, actor, reason='Testing')

    leave.refresh_from_db()
    assert leave.enabled is False
    log = AuditLog.objects.get(app_label='leave')
    assert log.action == 'module.disabled'
    assert log.details['reason'] == 'Testing'
