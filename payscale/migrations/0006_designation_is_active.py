from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('payscale', '0005_seed_kerala_da_rates')]

    operations = [
        migrations.AddField(
            model_name='designation',
            name='is_active',
            field=models.BooleanField(
                default=True,
                help_text='Inactive designations are hidden from new staff selections.',
            ),
        ),
    ]
