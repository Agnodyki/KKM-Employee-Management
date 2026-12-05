from django.db import migrations


OPTIONS = [
    ('salutation', 'mr', 'Mr.', 10),
    ('salutation', 'ms', 'Ms.', 20),
    ('salutation', 'mrs', 'Mrs.', 30),
    ('salutation', 'dr', 'Dr.', 40),
    ('salutation', 'prof', 'Prof.', 50),
    ('salutation', 'smt', 'Smt.', 60),
    ('salutation', 'sri', 'Sri', 70),
    ('sex', 'female', 'Female', 10),
    ('sex', 'male', 'Male', 20),
    ('sex', 'other', 'Other', 30),
    ('category', 'teaching', 'Teaching', 10),
    ('category', 'ministerial', 'Ministerial', 20),
    ('status', 'active', 'Active', 10),
    ('status', 'leave-without-pay', 'On leave without pay', 20),
    ('status', 'retired', 'Retired', 30),
    ('status', 'transferred', 'Transferred', 40),
]


def seed_employee_options(apps, schema_editor):
    option = apps.get_model('employee', 'EmployeeOption')
    for kind, code, label, sort_order in OPTIONS:
        option.objects.get_or_create(
            kind=kind,
            code=code,
            defaults={
                'label': label,
                'sort_order': sort_order,
                'enabled': True,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ('employee', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_employee_options, migrations.RunPython.noop),
    ]
