from django.db import migrations


MODULES = (
    (
        'annual',
        'Annual',
        ['core', 'employee', 'salary'],
        80,
        'The Annual module is disabled',
    ),
    (
        'incometax',
        'Income Tax',
        ['annual'],
        90,
        'The Income Tax module is disabled',
    ),
)


def update_modules(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    for app_label, name, dependencies, sort_order, disabled_message in MODULES:
        item, _created = module.objects.get_or_create(
            app_label=app_label,
            defaults={
                'name': name,
                'enabled': False,
                'depends_on': dependencies,
                'sort_order': sort_order,
                'is_core': False,
                'disabled_message': disabled_message,
            },
        )
        module.objects.filter(pk=item.pk).update(
            name=name,
            depends_on=dependencies,
            sort_order=sort_order,
            is_core=False,
            disabled_message=disabled_message,
        )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0004_dutyallowance_module_dependencies'),
    ]

    operations = [
        migrations.RunPython(update_modules, migrations.RunPython.noop),
    ]
