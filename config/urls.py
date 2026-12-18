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
from app.api.comment_views import budget_comment_detail, budget_comments
from asphalt.api.views import budget_asphalt_materials, budget_asphalt_routes
from bdi.api.views import (
    calculate_bdi_view,
    get_bdi,
    list_bdi_methods,
    list_bdis,
)
from ner.api.budget_ner import budget_ner
from ner.api.views import create_ner_calculation
from quotations.api.views import (
    budget_quotation_detail,
    budget_quotations,
    quotation_detail,
    quotations,
)
from mobilization.api.views import budget_mobilization
from fit.api.views import budget_fit
from annual_plans.api.views import (
    annual_plan_apply,
    annual_plan_detail,
    annual_plan_services,
    budget_annual_plan,
    budget_annual_plan_report,
    budget_annual_plans,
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
    path("budgets/<int:budget_id>/mobilization", budget_mobilization, name="budget-mobilization"),
    path("budgets/<int:budget_id>/fit", budget_fit, name="budget-fit"),
    path("budgets/<int:budget_id>/service-groups", budget_service_groups, name="budget-service-groups"),
    path("service-groups/<int:group_id>", service_group_detail, name="service-group-detail"),
    path("budgets/<int:budget_id>/annual-plan", budget_annual_plan, name="budget-annual-plan"),
    path("budgets/<int:budget_id>/annual-plan/report", budget_annual_plan_report, name="budget-annual-plan-report"),
    path("budgets/<int:budget_id>/annual-plans", budget_annual_plans, name="budget-annual-plans"),
    path("annual-plans/<int:plan_id>", annual_plan_detail, name="annual-plan-detail"),
    path("annual-plans/<int:plan_id>/services", annual_plan_services, name="annual-plan-services"),
    path("annual-plans/<int:plan_id>/apply", annual_plan_apply, name="annual-plan-apply"),
    path("budgets/<int:budget_id>/comments", budget_comments, name="budget-comments"),
    path(
        "budgets/<int:budget_id>/comments/<int:comment_id>",
        budget_comment_detail,
        name="budget-comment-detail",
    ),
    path("budgets/<int:budget_id>/asphalt-materials", budget_asphalt_materials, name="budget-asphalt-materials"),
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
