from django.contrib import admin

from asphalt.models import AsphaltOrigin


@admin.register(AsphaltOrigin)
class AsphaltOriginAdmin(admin.ModelAdmin):
    list_display = ("name", "municipality", "uf", "materials", "active")
    list_filter = ("uf", "active")
    list_editable = ("active",)
    search_fields = ("name", "municipality")

    @admin.display(description="Materiais")
    def materials(self, obj):
        return ", ".join(obj.material_codes) if obj.material_codes else "todos"
