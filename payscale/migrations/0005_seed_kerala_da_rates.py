from datetime import date

from django.db import migrations


STATE_RATES = (
    (date(2019, 7, 1), 0, 'G.O.(P)27/2021/Fin'),
    (date(2020, 1, 1), 4, 'G.O.(P)27/2021/Fin'),
    (date(2020, 7, 1), 7, 'G.O.(P)27/2021/Fin'),
    (date(2024, 4, 1), 9, 'G.O.(P)17/2024/Fin'),
    (date(2024, 10, 1), 12, 'G.O.(P)91/2024/Fin'),
    (date(2025, 4, 1), 15, 'G.O.(P)29/2025/Fin'),
    (date(2025, 8, 1), 18, 'G.O.(P)105/2025/Fin'),
    (date(2025, 10, 1), 22, 'G.O.(P)135/2025/Fin'),
    (date(2026, 2, 1), 25, 'G.O.(P)15/2026/Fin'),
    (date(2026, 3, 1), 35, 'G.O.(P)27/2026/Fin'),
    (date(2026, 10, 1), 37, 'G.O.(P)108/2026/Fin'),
)

UGC_RATES = (
    (date(2016, 1, 1), 0, 'G.O.(P)25/2021/Fin'),
    (date(2016, 7, 1), 2, 'G.O.(P)25/2021/Fin'),
    (date(2017, 1, 1), 4, 'G.O.(P)25/2021/Fin'),
    (date(2017, 7, 1), 5, 'G.O.(P)25/2021/Fin'),
    (date(2018, 1, 1), 7, 'G.O.(P)25/2021/Fin'),
    (date(2018, 7, 1), 9, 'G.O.(P)25/2021/Fin'),
    (date(2019, 1, 1), 12, 'G.O.(P)25/2021/Fin'),
    (date(2019, 7, 1), 17, 'G.O.(P)25/2021/Fin'),
    (date(2020, 1, 1), 21, 'G.O.(P)25/2021/Fin'),
    (date(2020, 7, 1), 25, 'G.O.(P)25/2021/Fin'),
    (date(2024, 4, 1), 31, 'G.O.(P)16/2024/Fin'),
    (date(2024, 10, 1), 34, 'G.O.(P)92/2024/Fin'),
    (date(2025, 4, 1), 38, 'G.O.(P)30/2025/Fin'),
    (date(2025, 8, 1), 42, 'G.O.(P)104/2025/Fin'),
    (date(2025, 10, 1), 46, 'G.O.(P)137/2025/Fin'),
    (date(2026, 2, 1), 50, 'G.O.(P)14/2026/Fin'),
    (date(2026, 3, 1), 58, 'G.O.(P)26/2026/Fin'),
    (date(2026, 10, 1), 60, 'G.O.(P)109/2026/Fin'),
)


def seed_da_rates(apps, schema_editor):
    DARate = apps.get_model('payscale', 'DARate')
    for scheme, rates in (
        ('kerala_state', STATE_RATES),
        ('ugc_teaching', UGC_RATES),
    ):
        for payable_from, percentage, order_reference in rates:
            DARate.objects.get_or_create(
                scheme=scheme,
                payable_from=payable_from,
                defaults={
                    'percentage': percentage,
                    'effective_from': payable_from,
                    'order_reference': order_reference,
                    'notes': 'Seeded from the Kerala Finance Department DA order timeline.',
                },
            )


class Migration(migrations.Migration):
    dependencies = [('payscale', '0004_hra_rules')]
    operations = [migrations.RunPython(seed_da_rates, migrations.RunPython.noop)]
