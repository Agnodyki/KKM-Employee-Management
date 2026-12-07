from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone

from .backups import DatabaseBackupError, create_database_backup
from .forms import UserCreationProfileForm
from .permissions import can_view_tax_data
from .models import AccountProfile, AuditLog, Module
from .services import set_module_enabled


User = get_user_model()


class AccountProfileInline(admin.StackedInline):
    model = AccountProfile
    extra = 0
    can_delete = False
    fields = (
        'staff_type', 'pay_scheme', 'pay_level_code', 'designation_name',
        'must_change_password', 'failed_attempts', 'locked_until',
    )
    readonly_fields = ('failed_attempts', 'locked_until')


try:
    admin.site.unregister(User)
except admin.sites.NotRegistered:
    pass


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    add_form = UserCreationProfileForm
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('username', 'first_name', 'last_name', 'email', 'password1', 'password2'),
        }),
        ('Employment profile', {
            'description': 'Select the staff type and approved pay details for this account.',
            'fields': ('staff_type', 'pay_scheme', 'pay_level', 'designation'),
        }),
    )
    inlines = (AccountProfileInline,)


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ('name', 'app_label', 'enabled', 'is_core', 'sort_order')
    list_editable = ('enabled', 'sort_order')
    readonly_fields = ('is_core',)

    def save_model(self, request, obj, form, change):
        if change:
            previous = Module.objects.get(pk=obj.pk)
            if previous.enabled != obj.enabled:
                try:
                    set_module_enabled(
                        previous,
                        obj.enabled,
                        request.user,
                        'Changed in Django admin',
                    )
                    obj.enabled = previous.enabled
                    return
                except ValidationError as exc:
                    messages.error(request, '; '.join(exc.messages))
                    return
        super().save_model(request, obj, form, change)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'actor', 'action', 'app_label')
    list_filter = ('actor', 'created_at', 'app_label', 'action')
    date_hierarchy = 'created_at'
    search_fields = ('actor__username', 'actor__email', 'object_id', 'action')
    change_list_template = 'admin/core/auditlog/change_list.html'
    readonly_fields = (
        'actor',
        'action',
        'app_label',
        'object_id',
        'details',
        'created_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request):
        return False

    @staticmethod
    def _is_admin_role(user):
        return user.is_superuser or user.groups.filter(name='Admin').exists()

    def has_module_permission(self, request):
        return self._is_admin_role(request.user)

    def has_view_permission(self, request, obj=None):
        return self._is_admin_role(request.user)

    def get_urls(self):
        return [
            path(
                'backup-database/',
                self.admin_site.admin_view(self.backup_database_view),
                name='core_auditlog_backup',
            ),
            *super().get_urls(),
        ]

    def changelist_view(self, request, extra_context=None):
        extra_context = {
            **(extra_context or {}),
            'has_backup_permission': self._is_admin_role(request.user),
        }
        return super().changelist_view(request, extra_context=extra_context)

    def backup_database_view(self, request):
        if not self._is_admin_role(request.user):
            raise PermissionDenied
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        try:
            backups = create_database_backup()
        except DatabaseBackupError as exc:
            messages.error(request, str(exc))
        else:
            AuditLog.objects.create(
                actor=request.user,
                action='database.backup.created',
                app_label='core',
                object_id=timezone.now().isoformat(),
                details={'paths': [str(path) for path in backups]},
            )
            messages.success(
                request,
                'Database backup created: ' + ', '.join(map(str, backups)),
            )
        return redirect(reverse('admin:core_auditlog_changelist'))

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if not can_view_tax_data(request.user):
            queryset = queryset.exclude(app_label='incometax').exclude(
                action='salary.month.processed',
            )
        return queryset


@admin.register(AccountProfile)
class AccountProfileAdmin(admin.ModelAdmin):
    list_display = (
        'user', 'staff_type', 'pay_scheme', 'pay_level_code', 'designation_name',
        'must_change_password', 'failed_attempts', 'locked_until',
    )
    list_filter = ('staff_type', 'pay_scheme', 'must_change_password')
    search_fields = ('user__username', 'user__email', 'designation_name', 'pay_level_code')
