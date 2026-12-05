from django.db import migrations


DEDUCTION_TYPES = (
    ('pf-gpf-kasepf', 'PF / GPF / KASEPF', 10),
    ('nps-employee', 'NPS employee contribution', 20),
    ('gpais', 'GPAIS', 30),
    ('state-life-insurance', 'State Life Insurance', 40),
    ('family-benefit-scheme', 'Family Benefit Scheme', 50),
    ('lic-premium', 'LIC premium', 60),
    ('medisep', 'Medisep', 70),
    ('professional-tax', 'Professional tax', 80),
    ('society-recovery', 'Society recovery', 90),
    ('union-subscription', 'Union subscription', 100),
)


def seed_deductions(apps, schema_editor):
    module = apps.get_model('core', 'Module')
    deductions_module, _created = module.objects.get_or_create(
        app_label='deductions',
        defaults={
            'name': 'Deductions',
            'enabled': False,
            'depends_on': ['core', 'employee', 'salary'],
            'sort_order': 50,
            'is_core': False,
        },
    )
    deductions_module.depends_on = ['core', 'employee', 'salary']
    deductions_module.save(update_fields=('depends_on',))

    deduction_type = apps.get_model('deductions', 'DeductionType')
    for code, name, order in DEDUCTION_TYPES:
        deduction_type.objects.get_or_create(
            code=code,
            effective_from=None,
            defaults={
                'name': name,
                'calculation_type': '',
                'rate': None,
                'slab_rates': [],
                'employer_rate': None,
                'applicable_category': 'all',
                'order_of_deduction': order,
                'order_reference': '',
                'rate_status': 'to_confirm',
                'active': True,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0002_seed_modules'),
        ('deductions', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_deductions, migrations.RunPython.noop),
    ]
