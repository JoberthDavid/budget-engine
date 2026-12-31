from django.contrib import admin
from django.urls import include, path

from app.api.abc_views import budget_abc_compositions, budget_abc_inputs
from app.api.budget_views import (
    budget_bdi_detail,
    budget_bdis,
    budget_detail,
    budget_services,
    composition_detail,
    project_budgets,
    project_detail,
    projects,
    service_compositions,
    service_detail,
)
from app.api.schedule_views import budget_schedule
from app.api.views import calculate_budget, health
from app.api.canteiro_views import budget_canteiro, budget_canteiro_composition
from app.api.comment_views import budget_comment_detail, budget_comments
from anp.api.views import budget_anp_materials
from asphalt.api.views import budget_asphalt_compositions, budget_asphalt_materials, budget_asphalt_routes
from bdi.api.views import (
    calculate_bdi_view,
    get_bdi,
    list_bdi_methods,
    list_bdis,
)
from ner.api.budget_ner import budget_ner
from app.api.site_views import budget_site_map
from ner.api.views import create_ner_calculation
from quotations.api.views import (
    budget_quotation_detail,
    budget_quotations,
    quotation_detail,
    quotations,
)
from local_administration.api.views import (
    budget_local_administration,
    budget_local_administration_composition,
    budget_local_administration_workforce,
)
from mobilization.api.views import budget_mobilization
from reports.api.views import budget_reports, report_detail, report_file
from fit.api.views import budget_fit
from work_plans.api.views import (
    budget_work_plans,
    work_plan_calculation,
    work_plan_detail,
    work_plan_schedule,
    work_plan_services,
)
from input_values.api.finalization_views import budget_calculation_data, budget_finalization
from own_items.api.views import (
    own_item_detail,
    own_item_next_code,
    own_item_structure,
    own_items,
    project_own_item_price,
    project_own_item_prices,
)
from input_values.api.substitution_views import budget_input_substitutions, input_substitution_detail
from input_values.api.structure_views import budget_composition_structures, composition_structure_detail
from input_values.api.views import (
    budget_input_value_from_quotation,
    budget_input_values,
    input_value_detail,
)
from app.api.group_views import budget_service_groups, service_group_detail
from transports.api.views import (
    budget_composition_transport,
    budget_transport_routes,
    budget_transport_services,
    budget_transports,
)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health", health, name="health"),
    path("bdi", list_bdis, name="list-bdis"),
    path("bdi/methods", list_bdi_methods, name="list-bdi-methods"),
    path("bdi/calculate", calculate_bdi_view, name="calculate-bdi"),
    path("bdi/<int:bdi_id>", get_bdi, name="get-bdi"),
    path("budgets/calculate", calculate_budget, name="calculate-budget"),
    path("budgets/<int:budget_id>/canteiro", budget_canteiro, name="budget-canteiro"),
    path(
        "budgets/<int:budget_id>/canteiro/composition",
        budget_canteiro_composition,
        name="budget-canteiro-composition",
    ),
    path("projects", projects, name="projects"),
    path("projects/<int:project_id>", project_detail, name="project-detail"),
    path("projects/<int:project_id>/budgets", project_budgets, name="project-budgets"),
    path("budgets/<int:budget_id>", budget_detail, name="budget-detail"),
    path("budgets/<int:budget_id>/services", budget_services, name="budget-services"),
    path("services/<int:service_id>", service_detail, name="service-detail"),
    path(
        "services/<int:service_id>/compositions",
        service_compositions,
        name="service-compositions",
    ),
    path(
        "budget-compositions/<int:composition_id>",
        composition_detail,
        name="budget-composition-detail",
    ),
    path("budgets/<int:budget_id>/bdis", budget_bdis, name="budget-bdis"),
    path(
        "budget-bdis/<int:budget_bdi_id>",
        budget_bdi_detail,
        name="budget-bdi-detail",
    ),
    path("ner/calculations", create_ner_calculation, name="create-ner-calculation"),
    path("budgets/<int:budget_id>/ner", budget_ner, name="budget-ner"),
    path("budgets/<int:budget_id>/site-map", budget_site_map, name="budget-site-map"),
    path(
        "budgets/<int:budget_id>/abc/compositions",
        budget_abc_compositions,
        name="budget-abc-compositions",
    ),
    path(
        "budgets/<int:budget_id>/abc/inputs",
        budget_abc_inputs,
        name="budget-abc-inputs",
    ),
    path("budgets/<int:budget_id>/schedule", budget_schedule, name="budget-schedule"),
    path("budgets/<int:budget_id>/transports", budget_transports, name="budget-transports"),
    path(
        "budgets/<int:budget_id>/transports/compositions/<str:composition_id>",
        budget_composition_transport,
        name="budget-composition-transport",
    ),
    path(
        "budgets/<int:budget_id>/transports/routes",
        budget_transport_routes,
        name="budget-transport-routes",
    ),
    path(
        "budgets/<int:budget_id>/transports/services",
        budget_transport_services,
        name="budget-transport-services",
    ),
    path(
        "budgets/<int:budget_id>/local-administration",
        budget_local_administration,
        name="budget-local-administration",
    ),
    path(
        "budgets/<int:budget_id>/local-administration/workforce",
        budget_local_administration_workforce,
        name="budget-local-administration-workforce",
    ),
    path(
        "budgets/<int:budget_id>/local-administration/composition",
        budget_local_administration_composition,
        name="budget-local-administration-composition",
    ),
    path("budgets/<int:budget_id>/mobilization", budget_mobilization, name="budget-mobilization"),
    path("budgets/<int:budget_id>/fit", budget_fit, name="budget-fit"),
    path("budgets/<int:budget_id>/reports", budget_reports, name="budget-reports"),
    path("reports/<int:report_id>", report_detail, name="report-detail"),
    path("reports/<int:report_id>/file", report_file, name="report-file"),
    path("budgets/<int:budget_id>/service-groups", budget_service_groups, name="budget-service-groups"),
    path("service-groups/<int:group_id>", service_group_detail, name="service-group-detail"),
    path("budgets/<int:budget_id>/work-plans", budget_work_plans, name="budget-work-plans"),
    path("work-plans/<int:plan_id>", work_plan_detail, name="work-plan-detail"),
    path("work-plans/<int:plan_id>/services", work_plan_services, name="work-plan-services"),
    path("work-plans/<int:plan_id>/calculation", work_plan_calculation, name="work-plan-calculation"),
    path("work-plans/<int:plan_id>/schedule", work_plan_schedule, name="work-plan-schedule"),
    path("budgets/<int:budget_id>/input-values", budget_input_values, name="budget-input-values"),
    path("budgets/<int:budget_id>/finalization", budget_finalization, name="budget-finalization"),
    path("budgets/<int:budget_id>/calculation-data", budget_calculation_data, name="budget-calculation-data"),
    path(
        "budgets/<int:budget_id>/input-values/from-quotation",
        budget_input_value_from_quotation,
        name="budget-input-value-from-quotation",
    ),
    path("input-values/<int:input_value_id>", input_value_detail, name="input-value-detail"),
    path(
        "budgets/<int:budget_id>/input-substitutions",
        budget_input_substitutions,
        name="budget-input-substitutions",
    ),
    path(
        "input-substitutions/<int:substitution_id>",
        input_substitution_detail,
        name="input-substitution-detail",
    ),
    path("own-items", own_items, name="own-items"),
    path("own-items/next-code", own_item_next_code, name="own-item-next-code"),
    path("own-items/<int:own_item_id>", own_item_detail, name="own-item-detail"),
    path("own-items/<int:own_item_id>/structure", own_item_structure, name="own-item-structure"),
    path("projects/<int:project_id>/own-item-prices", project_own_item_prices, name="project-own-item-prices"),
    path(
        "projects/<int:project_id>/own-item-prices/<int:own_item_id>",
        project_own_item_price,
        name="project-own-item-price",
    ),
    path(
        "budgets/<int:budget_id>/composition-structures",
        budget_composition_structures,
        name="budget-composition-structures",
    ),
    path(
        "composition-structures/<int:structure_id>",
        composition_structure_detail,
        name="composition-structure-detail",
    ),
    path("budgets/<int:budget_id>/comments", budget_comments, name="budget-comments"),
    path(
        "budgets/<int:budget_id>/comments/<int:comment_id>",
        budget_comment_detail,
        name="budget-comment-detail",
    ),
    path("budgets/<int:budget_id>/anp-materials", budget_anp_materials, name="budget-anp-materials"),
    path("budgets/<int:budget_id>/asphalt-materials", budget_asphalt_materials, name="budget-asphalt-materials"),
    path(
        "budgets/<int:budget_id>/asphalt-materials/compositions",
        budget_asphalt_compositions,
        name="budget-asphalt-compositions",
    ),
    path(
        "budgets/<int:budget_id>/asphalt-materials/routes",
        budget_asphalt_routes,
        name="budget-asphalt-routes",
    ),
    path("occurrences/", include("occurrences.api.urls")),
    path("quotations", quotations, name="quotations"),
    path("quotations/<int:quotation_id>", quotation_detail, name="quotation-detail"),
    path("budgets/<int:budget_id>/quotations", budget_quotations, name="budget-quotations"),
    path(
        "budgets/<int:budget_id>/quotations/<int:link_id>",
        budget_quotation_detail,
        name="budget-quotation-detail",
    ),
]
