from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0005_annual_incometax_module_dependencies')]

    operations = [
        migrations.AddField(model_name='accountprofile', name='designation_name', field=models.CharField(blank=True, max_length=160)),
        migrations.AddField(model_name='accountprofile', name='pay_level_code', field=models.CharField(blank=True, max_length=30)),
        migrations.AddField(
            model_name='accountprofile', name='pay_scheme',
            field=models.CharField(choices=[('ugc_teaching', 'UGC scale'), ('kerala_state', 'Kerala State scale')], default='kerala_state', max_length=30),
        ),
        migrations.AddField(
            model_name='accountprofile', name='staff_type',
            field=models.CharField(choices=[('teacher', 'Teacher'), ('ministerial', 'Ministerial staff')], default='ministerial', max_length=20),
        ),
    ]
