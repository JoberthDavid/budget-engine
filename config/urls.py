from django.contrib import admin
from django.urls import include, path

from accounts.sso import manifold_login
from app.api.views import calculate_budget, health
from bdi.api.views import (
    get_bdi,
    list_bdis,
    list_bdi_methods,
)
from ner.api.views import (
    create_ner_calculation,
    list_ner_stations,
)


urlpatterns = [
    # Login integrado: o admin do Manifold envia o token para cá (app accounts).
    path("admin/sso/", manifold_login, name="manifold_login"),
    path("admin/", admin.site.urls),
    path("health", health, name="health"),
    path("bdi", list_bdis, name="list-bdis"),
    path("bdi/methods", list_bdi_methods, name="list-bdi-methods"),
    path("bdi/<int:bdi_id>", get_bdi, name="get-bdi"),
    path("budgets/calculate", calculate_budget, name="calculate-budget"),
    path("ner/stations", list_ner_stations, name="list-ner-stations"),
    path("ner/calculations", create_ner_calculation, name="create-ner-calculation"),
    path("occurrences/", include("occurrences.api.urls")),
]
