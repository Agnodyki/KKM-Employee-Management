from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('employee', '0004_employee_is_demo')]

    operations = [
        migrations.AddField(
            model_name='employee',
            name='hra_class',
            field=models.CharField(
                choices=[
                    ('A', 'Class A - Corporation'),
                    ('B', 'Class B - District-headquarters municipality'),
                    ('C', 'Class C - Other municipality'),
                    ('D', 'Class D - Panchayat'),
                ],
                default='D',
                help_text='Kerala HRA station class used for the monthly percentage and limits.',
                max_length=1,
            ),
        ),
    ]
