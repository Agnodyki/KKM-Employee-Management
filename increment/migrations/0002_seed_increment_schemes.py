from django.db import migrations


SCHEMES = ('ugc_teaching', 'kerala_state')


def seed_scheme_placeholders(apps, schema_editor):
    rule = apps.get_model('increment', 'IncrementRule')
    for scheme in SCHEMES:
        rule.objects.get_or_create(
            scheme=scheme,
            defaults={
                'increment_dates': [],
                'minimum_qualifying_service_months': None,
                'probation_months': None,
                'first_increment_on_probation_completion': None,
                'effective_from': None,
                'effective_to': None,
                'order_reference': '',
                'status': 'to_confirm',
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('increment', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_scheme_placeholders, migrations.RunPython.noop),
    ]
