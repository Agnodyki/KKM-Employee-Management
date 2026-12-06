from django.contrib import admin
from django.core.exceptions import ValidationError
from django.contrib import messages

from .permissions import can_view_tax_data
from .models import AccountProfile, AuditLog, Module
from .services import set_module_enabled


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
    list_filter = ('action', 'app_label', 'created_at')
    search_fields = ('actor__username', 'object_id')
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

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if not can_view_tax_data(request.user):
            queryset = queryset.exclude(app_label='incometax').exclude(
                action='salary.month.processed',
            )
        return queryset


@admin.register(AccountProfile)
class AccountProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'must_change_password', 'failed_attempts', 'locked_until')
