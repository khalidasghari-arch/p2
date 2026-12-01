"""Access helpers for mentorship and skill_lab; no changes to other apps."""
from functools import wraps
from django.contrib.admin import ModelAdmin
from django.core.exceptions import PermissionDenied
from hiva.admin_utils import ProvinceRestrictedAdminMixin as ExistingProvinceMixin
from hiva.admin_utils import user_province

READ_ONLY_GROUP = 'Read-only – All Apps'


def is_all_provinces_read_only(request):
    user = request.user
    if not (user.is_authenticated and user.is_active and user.is_staff) or user.is_superuser:
        return False
    if not hasattr(request, '_mentorship_skilllab_read_only'):
        request._mentorship_skilllab_read_only = user.groups.filter(name=READ_ONLY_GROUP).exists()
    return request._mentorship_skilllab_read_only


def can_view_all_provinces(request):
    user = request.user
    return bool(user.is_authenticated and user.is_active and user.is_staff and
                (user.is_superuser or is_all_provinces_read_only(request)))


class ReadOnlyAdminMixin:
    """Keep model view permissions; deny writes and bulk actions for this group."""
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
        if is_all_provinces_read_only(request):
            return {}
        return super().get_actions(request)

    def get_urls(self):
        # Include custom admin endpoints, including those supplied by other mixins.
        urls = super().get_urls()
        for pattern in urls:
            if not hasattr(pattern, 'callback'):
                continue
            callback = pattern.callback
            @wraps(callback)
            def guarded(request, *args, _callback=callback, **kwargs):
                if is_all_provinces_read_only(request) and request.method not in ('GET', 'HEAD', 'OPTIONS'):
                    raise PermissionDenied('This account has read-only access.')
                return _callback(request, *args, **kwargs)
            pattern.callback = guarded
        return urls


class ProvinceRestrictedAdminMixin(ExistingProvinceMixin):
    def get_queryset(self, request):
        if is_all_provinces_read_only(request):
            return ModelAdmin.get_queryset(self, request)
        if not request.user.is_superuser and user_province(request) is None:
            return ModelAdmin.get_queryset(self, request).none()
        return super().get_queryset(request)
