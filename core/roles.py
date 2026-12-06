from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType


ROLE_GROUPS = ('Admin', 'Officer', 'Viewer', 'Employee')

OFFICER_PERMISSION_LIMITS = {
    ('employee', 'employee'): {'view', 'add', 'change'},
    ('payscale', 'employeepayassignment'): {'view', 'add', 'change'},
    ('salary', 'salarymonth'): {'view', 'add', 'change'},
    ('salary', 'salaryemployeeinput'): {'view', 'add', 'change'},
    ('salary', 'salaryline'): {'view', 'add', 'change'},
    ('deductions', 'employeededuction'): {'view', 'add', 'change'},
    ('deductions', 'loanaccount'): {'view', 'add', 'change'},
    ('deductions', 'loanrecovery'): {'view'},
    ('leave', 'leaveapplication'): {'view', 'add', 'change'},
    ('leave', 'leaveledger'): {'view'},
    ('leave', 'leavecreditrun'): {'view'},
    ('dutyallowance', 'dutyassignment'): {'view', 'add', 'change'},
    ('annual', 'annualreport'): {'view'},
    ('incometax', 'employeetaxdeclaration'): {'view', 'add', 'change'},
    ('incometax', 'declaredtaxdeduction'): {'view', 'add', 'change'},
}

VIEWER_PERMISSION_LIMITS = {
    ('payscale', 'payscaleversion'): {'view'},
    ('payscale', 'paylevel'): {'view'},
    ('payscale', 'paymatrix'): {'view'},
    ('payscale', 'designation'): {'view'},
    ('payscale', 'darate'): {'view'},
    ('payscale', 'allowancetype'): {'view'},
    ('deductions', 'deductiontype'): {'view'},
    ('leave', 'leaveruleset'): {'view'},
    ('leave', 'leavetype'): {'view'},
    ('leave', 'leavecombination'): {'view'},
    ('leave', 'leaveholiday'): {'view'},
    ('dutyallowance', 'dutytype'): {'view'},
    ('dutyallowance', 'dutytypeslab'): {'view'},
}


def _permissions_for_limits(limits):
    permission_rows = []
    for (app_label, model_name), actions in limits.items():
        try:
            model = apps.get_model(app_label, model_name)
        except LookupError:
            continue
        content_type = ContentType.objects.get_for_model(model)
        codenames = {f'{action}_{model_name}' for action in actions}
        permission_rows.extend(
            Permission.objects.filter(
                content_type=content_type,
                codename__in=codenames,
            )
        )
    return permission_rows


def configure_default_roles():
    all_permissions = list(Permission.objects.all())
    initial_permissions = {
        'Admin': all_permissions,
        'Officer': _permissions_for_limits(OFFICER_PERMISSION_LIMITS),
        'Viewer': _permissions_for_limits(VIEWER_PERMISSION_LIMITS),
        'Employee': [],
    }
    for role_name in ROLE_GROUPS:
        group, created = Group.objects.get_or_create(name=role_name)
        if created or not group.permissions.exists():
            group.permissions.set(initial_permissions[role_name])
