from django.db import migrations


def seed_salary_settings(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    salary_module, _created = module.objects.get_or_create(
        app_label='salary',
        defaults={
            'name': 'Salary',
            'enabled': False,
            'depends_on': ['core', 'employee', 'payscale'],
            'sort_order': 40,
            'is_core': False,
        },
    )
    salary_module.depends_on = ['core', 'employee', 'payscale']
    salary_module.save(update_fields=('depends_on',))
    configuration = apps.get_model('salary', 'SalaryConfiguration')
    configuration.objects.get_or_create(
        pk=1,
        defaults={
            'institution_name': 'Kerala Kalamandalam',
            'da_rounding_rule': 'ROUND_HALF_UP',
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0002_seed_modules'),
        ('employee', '0003_alter_employee_phd_date_and_more'),
        ('payscale', '0003_version_designations'),
        ('salary', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_salary_settings, migrations.RunPython.noop),
    ]
