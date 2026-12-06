def can_view_tax_data(user):
    if not user.is_authenticated:
        return False
    return user.is_superuser or user.groups.filter(
        name__in=('Admin', 'Officer'),
    ).exists()
