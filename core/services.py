from django.core.exceptions import ValidationError

from .models import AuditLog, Module


def set_module_enabled(module, enabled, actor, reason=''):
    if module.is_core:
        raise ValidationError('Core modules cannot be switched off.')

    if enabled:
        allowed, missing = module.can_enable()
        if not allowed:
            raise ValidationError(
                f'Missing enabled dependencies: {", ".join(missing)}'
            )
    else:
        allowed, dependants = module.can_disable()
        if not allowed:
            raise ValidationError(
                f'Active modules depend on this module: {", ".join(dependants)}'
            )

    previous = module.enabled
    if previous == enabled:
        return module

    module.enabled = enabled
    module.full_clean()
    module.save(update_fields=('enabled',))
    AuditLog.objects.create(
        actor=actor,
        action='module.enabled' if enabled else 'module.disabled',
        app_label=module.app_label,
        object_id=str(module.pk),
        details={
            'module': module.app_label,
            'previous': previous,
            'enabled': enabled,
            'reason': reason,
        },
    )
    return module
