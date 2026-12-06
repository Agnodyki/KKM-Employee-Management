from django.db import migrations


def update_dutyallowance_module(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    item, _created = module.objects.get_or_create(
        app_label='dutyallowance',
        defaults={
            'name': 'Duty Allowance',
            'enabled': False,
            'depends_on': ['core', 'employee', 'salary'],
            'sort_order': 70,
            'is_core': False,
            'disabled_message': 'The Duty Allowance module is disabled',
        },
    )
    module.objects.filter(pk=item.pk).update(
        name='Duty Allowance',
        depends_on=['core', 'employee', 'salary'],
        sort_order=70,
        is_core=False,
        disabled_message='The Duty Allowance module is disabled',
    )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0003_increment_module_dependencies'),
    ]

    operations = [
        migrations.RunPython(
            update_dutyallowance_module,
            migrations.RunPython.noop,
        ),
    ]
