from core.models import AuditLog


def save_audited_formset(request, formset, app_label='dutyallowance'):
    changes = []
    deleted = []
    for form in formset.forms:
        if not hasattr(form, 'cleaned_data'):
            continue
        if form.cleaned_data.get('DELETE') and form.instance.pk:
            deleted.append(form.instance)
        elif form.has_changed():
            changes.append((
                form.instance,
                tuple(form.changed_data),
                form.instance.pk is None,
            ))
    formset.save()
    for instance, changed_fields, created in changes:
        AuditLog.objects.create(
            actor=request.user,
            action=(
                f'{instance._meta.model_name}.created'
                if created
                else f'{instance._meta.model_name}.updated'
            ),
            app_label=app_label,
            object_id=str(instance.pk),
            details={'changed_fields': list(changed_fields)},
        )
    for instance in deleted:
        AuditLog.objects.create(
            actor=request.user,
            action=f'{instance._meta.model_name}.deleted',
            app_label=app_label,
            object_id=str(instance.pk),
            details={},
        )
