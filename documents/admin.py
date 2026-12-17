from django.contrib import admin
from .models import Document, Version, Grant, Audit, Review, Draft, MaintenanceJob

admin.site.register(Grant)


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    readonly_fields = ('retention_until',)

    def has_delete_permission(self, request, obj=None):
        # Retained records cannot be removed through the administration console.
        return False


@admin.register(Version, Audit, Review, Draft, MaintenanceJob)
class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
