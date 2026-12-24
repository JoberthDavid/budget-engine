"""Mapa do canteiro de obras do orçamento (app.site), já com tudo o que as
telas mostram em volta dele.

GET budgets/<id>/site-map
    {"site": {"latitude", "longitude"},
     "ner": {"calculation_id", "ner", "latitude", "longitude",
             "stations": [{"code", "name", "latitude", "longitude", "nere", "distance_km"}]} | null,
     "origins": [{"id", "name", "kind", "municipality", "uf", "latitude", "longitude", "straight_km"}],
     "messages": [...]}

As origens são as refinarias e distribuidoras com coordenadas do
pricebook-engine (as mesmas dos materiais asfálticos); sem o pricebook, a
lista vem vazia e o motivo vai em messages.
"""

from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.models import Budget
from app.site import site_payload, site_point
from security.authentication import ManifoldJWTAuthentication


class HasBudgetSiteScope(_MethodScope):
    method_scopes = {"GET": "budgets:budgets:read"}


def _text(value):
    return None if value is None else str(value)


def _ner(budget):
    from ner.models import BudgetMowingWorkload

    workload = (
        BudgetMowingWorkload.objects.select_related("calculation", "location")
        .prefetch_related("calculation__stations")
        .filter(budget=budget)
        .first()
    )
    if workload is None:
        return None
    calculation = workload.calculation
    return {
        "calculation_id": calculation.pk,
        "ner": calculation.ner,
        "latitude": _text(workload.location.latitude),
        "longitude": _text(workload.location.longitude),
        "stations": [
            {
                "code": station.station_code_snapshot,
                "name": station.station_name_snapshot,
                "latitude": _text(station.latitude_snapshot),
                "longitude": _text(station.longitude_snapshot),
                "nere": _text(station.nere_snapshot),
                "distance_km": _text(station.distance_km),
            }
            for station in calculation.stations.all()
        ],
    }


def _origins(budget, messages):
    from asphalt import application
    from asphalt.domain import straight_km
    from quotations.domain.sicro import PricebookError

    try:
        records = application.get_asphalt_prices().origins()
    except PricebookError as exc:
        messages.append(f"Refinarias e distribuidoras indisponíveis: {exc}")
        return []
    site = site_point(budget)
    return [
        {
            "id": origin.id,
            "name": origin.name,
            "kind": origin.kind,
            "municipality": origin.municipality,
            "uf": origin.uf,
            "latitude": _text(origin.latitude),
            "longitude": _text(origin.longitude),
            "straight_km": _text(straight_km(origin.latitude, origin.longitude, *site)) if site else None,
        }
        for origin in records
        if origin.active and origin.latitude is not None and origin.longitude is not None
    ]


def site_map_data(budget) -> dict:
    """O corpo do GET (também usado no relatório XLSX)."""
    messages = []
    return {
        "budget_id": budget.pk,
        "site": site_payload(budget),
        "ner": _ner(budget),
        "origins": _origins(budget, messages),
        "messages": messages,
    }


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetSiteScope])
def budget_site_map(request, budget_id):
    return Response(site_map_data(get_object_or_404(Budget, pk=budget_id)))
