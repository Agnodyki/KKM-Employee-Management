from django.db import migrations


MODULES = [
    ('Core', 'core', True, [], 10),
    ('Employee', 'employee', True, [], 20),
    ('Pay Scale', 'payscale', False, ['employee'], 30),
    ('Salary', 'salary', False, ['employee', 'payscale'], 40),
    ('Deductions', 'deductions', False, ['salary'], 50),
    ('Increment', 'increment', False, ['salary'], 60),
    ('Duty Allowance', 'dutyallowance', False, ['salary'], 70),
    ('Annual', 'annual', False, ['salary'], 80),
    ('Income Tax', 'incometax', False, ['annual'], 90),
    ('Reports', 'reports', False, ['salary'], 100),
    ('Leave', 'leave', False, ['employee'], 110),
]


def seed_modules(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    for name, app_label, enabled, depends_on, sort_order in MODULES:
        module.objects.get_or_create(
            app_label=app_label,
            defaults={
                'name': name,
                'enabled': enabled,
                'depends_on': depends_on,
                'sort_order': sort_order,
                'is_core': app_label in ('core', 'employee'),
            },
        )


def remove_seeded_modules(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    module.objects.filter(app_label__in=[row[1] for row in MODULES]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_modules, remove_seeded_modules),
    ]
