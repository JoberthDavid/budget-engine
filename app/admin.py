from django.contrib import admin

from app.models import (
    Project,
    Budget,
    BudgetDomain,
    BudgetService,
    BudgetComposition,
    CompositionInputsCache,
    Canteiro,
    CanteiroInstallation,
)


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("id", "code", "name", "created_at", "updated_at")
    search_fields = ("code", "name")


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "project",
        "source_file_uf",
        "methodology",
        "type_system",
        "monetary_base_date",
        "status",
    )
    list_filter = (
        "methodology",
        "type_system",
        "status",
        "source_file_uf",
    )
    search_fields = (
        "project__name",
        "source_file_uf",
    )


@admin.register(BudgetDomain)
class BudgetDomainAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "budget",
        "highway",
        "initial_km",
        "final_km",
        "snv",
    )
    search_fields = (
        "highway",
        "snv",
    )


@admin.register(BudgetService)
class BudgetServiceAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "budget",
        "label",
        "code",
        "description",
        "unit",
        "quantity",
    )
    list_filter = ("budget",)
    search_fields = (
        "code",
        "description",
    )


@admin.register(BudgetComposition)
class BudgetCompositionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "budget",
        "service",
        "budget_bdi",
        "label",
        "composition_id",
        "reference_base_date",
        "factor",
    )
    list_filter = (
        "budget",
        "budget_bdi",
    )
    search_fields = (
        "composition_id",
    )


@admin.register(CompositionInputsCache)
class CompositionInputsCacheAdmin(admin.ModelAdmin):
    list_display = (
        "composition_id",
        "reference_base_date",
        "source_file_uf",
        "methodology",
        "type_system",
        "monetary_base_date",
        "calculated_at",
    )
    list_filter = ("source_file_uf", "monetary_base_date", "methodology", "type_system")
    search_fields = ("composition_id",)
    readonly_fields = ("payload", "calculated_at")


@admin.register(Canteiro)
class CanteiroAdmin(admin.ModelAdmin):
    list_display = ("id", "budget", "nature", "manual_segment_length_km", "feat", "k2")
    list_filter = ("nature",)
    search_fields = ("budget__project__name",)


@admin.register(CanteiroInstallation)
class CanteiroInstallationAdmin(admin.ModelAdmin):
    list_display = ("id", "canteiro", "installation_code", "container_code", "quantity")
    list_filter = ("container_code",)
    readonly_fields = (
        "catalog_installation_id", "installation_code", "installation_name",
        "container_code", "container_description", "unit_area_m2",
    )
