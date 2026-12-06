from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('salary', '0005_salaryline_taxable')]

    operations = [
        migrations.AddField(
            model_name='salaryconfiguration',
            name='institution_address',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='salaryconfiguration',
            name='logo',
            field=models.ImageField(blank=True, null=True, upload_to='salary/logos/'),
        ),
        migrations.AddField(
            model_name='salaryconfiguration',
            name='payslip_layout',
            field=models.CharField(
                choices=[
                    ('a5_two_up', 'A5 payslips, two per A4 page'),
                    ('a4_one_up', 'A4 payslips, one per page'),
                ],
                default='a5_two_up',
                max_length=20,
            ),
        ),
    ]
