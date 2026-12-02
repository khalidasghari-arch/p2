"""Read-only access for gancgpnc admin routes."""
from functools import wraps
from django.core.exceptions import PermissionDenied

READ_ONLY_GROUP = 'Read-only – All Apps'

# Explicitly reviewed read-only exports; never allow actions by name prefix.
READ_ONLY_EXPORT_ACTIONS = frozenset({
    'export_ganc_first_session_excel',
    'export_ganc_second_session_excel',
    'export_ganc_third_session_excel',
    'export_ganc_fourth_session_excel',
    'export_delivery_to_excel',
    'export_pnc_first_session_excel',
    'export_pnc_second_session_excel',
})


def is_all_provinces_read_only(request):
    user = request.user
    if not (user.is_authenticated and user.is_active and user.is_staff) or user.is_superuser:
        return False
    if not hasattr(request, '_gancgpnc_all_provinces_read_only'):
        request._gancgpnc_all_provinces_read_only = user.groups.filter(name=READ_ONLY_GROUP).exists()
    return request._gancgpnc_all_provinces_read_only


def can_view_all_provinces(request):
    user = request.user
    return bool(user.is_authenticated and user.is_active and user.is_staff and
                (user.is_superuser or is_all_provinces_read_only(request)))


class ReadOnlyAdminMixin:
    """Keep model view permissions; deny writes and allow only reviewed Excel actions."""
    def has_add_permission(self, request, *args, **kwargs):
        if is_all_provinces_read_only(request):
            return False
        return super().has_add_permission(request, *args, **kwargs)

    def has_change_permission(self, request, obj=None):
        if is_all_provinces_read_only(request):
            return False
        return super().has_change_permission(request, obj=obj)

    def has_delete_permission(self, request, obj=None):
        if is_all_provinces_read_only(request):
            return False
        return super().has_delete_permission(request, obj=obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if is_all_provinces_read_only(request):
            if not self.has_view_permission(request):
                return {}
            return {name: action for name, action in actions.items()
                    if name in READ_ONLY_EXPORT_ACTIONS}
        return actions

    def _read_only_export_post(self, request):
        if request.method != 'POST' or '_save' in request.POST:
            return False
        if not self.has_view_permission(request):
            return False
        selected = [name for name in request.POST.getlist('action') if name]
        available = self.get_actions(request)
        return bool(selected) and all(
            name in READ_ONLY_EXPORT_ACTIONS and name in available
            for name in selected
        )

    def get_urls(self):
        # Include custom admin endpoints, including those supplied by other mixins.
        urls = super().get_urls()
        for pattern in urls:
            if not hasattr(pattern, 'callback'):
                continue
            callback = pattern.callback
            opts = self.model._meta
            is_changelist = pattern.name == f'{opts.app_label}_{opts.model_name}_changelist'
            @wraps(callback)
            def guarded(request, *args, _callback=callback, _is_changelist=is_changelist, **kwargs):
                if is_all_provinces_read_only(request) and request.method not in ('GET', 'HEAD', 'OPTIONS'):
                    if not (_is_changelist and self._read_only_export_post(request)):
                        raise PermissionDenied('This account has read-only access; only approved Excel exports are allowed.')
                return _callback(request, *args, **kwargs)
            pattern.callback = guarded
        return urls
