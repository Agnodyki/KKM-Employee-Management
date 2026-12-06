from django.db import migrations


NAMES = (
    'Principal',
    'Controller of Examinations',
    'Warden',
    'Vice Principal',
    'Head of Department',
    'NSS Officer',
    'NCC Officer',
    'Bursar',
)


def seed_duty_types(apps, schema_editor):
    duty_type = apps.get_model('dutyallowance', 'DutyType')
    for name in NAMES:
        duty_type.objects.get_or_create(
            name=name,
            defaults={
                'calculation_type': '',
                'rate': None,
                'taxable': None,
                'effective_from': None,
                'order_reference': '',
                'rate_status': 'to_confirm',
                'active': True,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('dutyallowance', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_duty_types, migrations.RunPython.noop),
    ]
