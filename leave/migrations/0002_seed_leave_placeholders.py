from django.db import migrations


RULE_SETS = (
    ('Kerala Service Rules', 'kerala_service_rules'),
    ('UGC', 'ugc'),
    ('Kerala Kalamandalam special', 'kalamandalam'),
)

LEAVE_TYPES = (
    ('casual', 'Casual'),
    ('earned', 'Earned'),
    ('half-pay', 'Half pay'),
    ('commuted', 'Commuted'),
    ('leave-not-due', 'Leave not due'),
    ('extraordinary', 'Extraordinary or without allowance'),
    ('maternity', 'Maternity'),
    ('paternity', 'Paternity'),
    ('special-casual', 'Special casual'),
    ('duty', 'Duty'),
    ('study', 'Study'),
    ('sabbatical', 'Sabbatical'),
    ('child-care', 'Child care'),
    ('kalamandalam-special', 'Kalamandalam special'),
)


def seed_leave_placeholders(apps, schema_editor):
    module_model = apps.get_model('core', 'Module')
    module, created = module_model.objects.get_or_create(
        app_label='leave',
        defaults={
            'name': 'Leave',
            'enabled': False,
            'depends_on': ['core', 'employee'],
            'sort_order': 110,
            'is_core': False,
        },
    )
    module.name = 'Leave'
    module.depends_on = ['core', 'employee']
    if created:
        module.enabled = False
        module.sort_order = 110
        module.is_core = False
    module.save(update_fields=('name', 'depends_on', 'enabled', 'sort_order', 'is_core'))

    rule_set_model = apps.get_model('leave', 'LeaveRuleSet')
    leave_type_model = apps.get_model('leave', 'LeaveType')
    option_model = apps.get_model('employee', 'EmployeeOption')
    mapping_model = apps.get_model('leave', 'CategoryRuleSet')

    for name, layer in RULE_SETS:
        rule_set, _created = rule_set_model.objects.get_or_create(
            name=name,
            effective_from=None,
            defaults={
                'layer': layer,
                'status': 'to_confirm',
                'priority_order': None,
                'order_reference': '',
            },
        )
        for code, leave_name in LEAVE_TYPES:
            leave_type_model.objects.get_or_create(
                rule_set=rule_set,
                code=code,
                effective_from=None,
                defaults={
                    'name': leave_name,
                    'status': 'to_confirm',
                    'order_reference': '',
                    'credit_dates': [],
                },
            )

    for category in option_model.objects.filter(kind='category'):
        mapping_model.objects.get_or_create(
            category=category,
            effective_from=None,
            defaults={
                'status': 'to_confirm',
                'order_reference': '',
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0002_seed_modules'),
        ('employee', '0003_alter_employee_phd_date_and_more'),
        ('leave', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_leave_placeholders, migrations.RunPython.noop),
    ]
