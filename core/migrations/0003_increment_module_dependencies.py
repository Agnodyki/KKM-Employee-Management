from django.db import migrations


def update_increment_module(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    item, _created = module.objects.get_or_create(
        app_label='increment',
        defaults={
            'name': 'Increment',
            'enabled': False,
            'depends_on': ['core', 'employee', 'payscale'],
            'sort_order': 60,
            'is_core': False,
            'disabled_message': 'The Increment module is disabled',
        },
    )
    module.objects.filter(pk=item.pk).update(
        name='Increment',
        depends_on=['core', 'employee', 'payscale'],
        sort_order=60,
        is_core=False,
        disabled_message='The Increment module is disabled',
    )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0002_seed_modules'),
    ]

    operations = [
        migrations.RunPython(update_increment_module, migrations.RunPython.noop),
    ]
