from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('salary', '0006_salaryconfiguration_report_settings')]

    operations = [
        migrations.AddField(
            model_name='salaryconfiguration',
            name='annual_report_title',
            field=models.CharField(default='Consolidated annual salary', max_length=180),
        ),
        migrations.AddField(
            model_name='salaryconfiguration',
            name='report_footer',
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name='salaryconfiguration',
            name='salary_slip_title',
            field=models.CharField(default='SALARY SLIP', max_length=120),
        ),
    ]
