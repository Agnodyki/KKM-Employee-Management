from django.db import migrations, models


def add_source_dates(apps, schema_editor):
    designation = apps.get_model('payscale', 'Designation')
    for row in designation.objects.select_related(
        'pay_level__scale_version'
    ).all():
        if row.pay_level_id:
            row.effective_from = row.pay_level.scale_version.effective_from
            row.order_reference = row.pay_level.scale_version.order_reference
            row.save(update_fields=['effective_from', 'order_reference'])


class Migration(migrations.Migration):
    dependencies = [
        ('payscale', '0002_employeepayassignment'),
    ]

    operations = [
        migrations.AlterField(
            model_name='designation',
            name='name',
            field=models.CharField(max_length=160),
        ),
        migrations.AddField(
            model_name='designation',
            name='effective_from',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='designation',
            name='order_reference',
            field=models.CharField(blank=True, max_length=160),
        ),
        migrations.RunPython(add_source_dates, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='designation',
            constraint=models.UniqueConstraint(
                fields=('name', 'effective_from'),
                name='payscale_designation_version_unique',
            ),
        ),
    ]
