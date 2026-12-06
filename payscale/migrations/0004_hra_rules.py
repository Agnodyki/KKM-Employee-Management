from datetime import date
from decimal import Decimal

from django.db import migrations, models


HRA_RULES = (
    ('A', Decimal('10'), Decimal('2300'), Decimal('10000')),
    ('B', Decimal('8'), Decimal('2000'), Decimal('8000')),
    ('C', Decimal('6'), Decimal('1500'), Decimal('6000')),
    ('D', Decimal('4'), Decimal('1200'), Decimal('4000')),
)


def seed_hra_rules(apps, schema_editor):
    allowance_model = apps.get_model('payscale', 'AllowanceType')
    for category in ('teaching', 'ministerial'):
        for station_class, rate, minimum, maximum in HRA_RULES:
            allowance_model.objects.get_or_create(
                name='House Rent Allowance',
                applicable_category=category,
                scheme='',
                hra_class=station_class,
                effective_from=date(2021, 3, 1),
                defaults={
                    'calculation_type': 'percentage',
                    'rate': rate,
                    'minimum_amount': minimum,
                    'maximum_amount': maximum,
                    'slab_rates': [],
                    'order_reference': 'G.O.(P) No.27/2021/Fin dated 10/02/2021',
                    'taxable': True,
                },
            )


class Migration(migrations.Migration):
    dependencies = [('payscale', '0003_version_designations')]

    operations = [
        migrations.AddField(
            model_name='allowancetype',
            name='scheme',
            field=models.CharField(
                blank=True,
                choices=[('ugc_teaching', 'UGC teaching'), ('kerala_state', 'Kerala State')],
                help_text='Leave empty when the approved rule applies to both pay schemes.',
                max_length=30,
            ),
        ),
        migrations.AddField(
            model_name='allowancetype',
            name='hra_class',
            field=models.CharField(
                blank=True,
                choices=[
                    ('A', 'Class A - Corporation'),
                    ('B', 'Class B - District-headquarters municipality'),
                    ('C', 'Class C - Other municipality'),
                    ('D', 'Class D - Panchayat'),
                ],
                help_text='Set this for station-class HRA rules; leave empty for other allowances.',
                max_length=1,
            ),
        ),
        migrations.AddField(
            model_name='allowancetype',
            name='minimum_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name='allowancetype',
            name='maximum_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.RunPython(seed_hra_rules, migrations.RunPython.noop),
    ]
