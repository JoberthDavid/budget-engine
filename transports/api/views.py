"""UC-10: transportes do orçamento.

GET   budgets/<id>/transports           relatório auxiliar (refresh=true
                                        recalcula os fatores)
PATCH budgets/<id>/transports           {"mode": "EMBEDDED" | "SERVICES"}
PUT   budgets/<id>/transports/routes    grava rotas por serviço e item:
      {"routes": [{"service_id": 7, "item_code": "M0082",
                   "origin": "Areal Planalto", "destination": "Obra",
                   "km_ln": "2", "km_rp": "0", "km_pv": "35.5", "km_fo": "0"}]}
      Rota sem origem, destino e distâncias é apagada.
POST  budgets/<id>/transports/services  importa as composições de
                                        transporte nos serviços (só no
                                        modo SERVICES)
GET   budgets/<id>/transports/compositions/<código>?service_id=&reference_base_date=
                                        transporte de uma composição, linha a
                                        linha (detalhe da composição)

Os fatores de transporte vêm do composition-engine (t por unidade de cada
composição, todos os níveis) e ficam em cache por composição e data-base.

Modo EMBEDDED (padrão, como no SICRO): o custo do transporte entra no custo
unitário das composições no cálculo do orçamento. Modo SERVICES: as
composições ficam sem transporte e cada serviço recebe as composições de
transporte da sua composição principal (transport_parent), com fator =
momento por unidade do serviço (t·km); quantidade do serviço × fator = o
momento. A importação é refeita a cada POST. Voltar para EMBEDDED apaga as
composições de transporte importadas (e os serviços de transporte do
comportamento antigo, um serviço por transporte).

Todas as respostas devolvem o relatório atualizado. Orçamento finalizado
não muda (409).
"""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response

from app.api.abc_views import _decimals_as_strings
from app.api.budget_permissions import _MethodScope
from app.models import Budget, BudgetComposition, BudgetService
from occurrences.models import SupplierLocation
from security.authentication import ManifoldJWTAuthentication
from transports.application import (
    CompositionNotInBudget,
    build_budget_report,
    composition_transport_detail,
    import_transport_compositions,
    remove_transport_compositions,
    transport_mode,
)
from transports.domain.report import VIAS
from transports.models import BudgetTransportConfig, ServiceTransportRoute

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."
KM_FIELDS = tuple(f"km_{via.lower()}" for via in VIAS)


class HasBudgetTransportScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "PATCH": "budgets:budgets:update",
        "PUT": "budgets:budgets:update",
        "POST": "budgets:budgets:update",
    }


def get_transport_factors():
    """Porta dos fatores de transporte (trocada nos testes)."""
    from transports.adapters.composition_engine import TransportFactorsAdapter

    return TransportFactorsAdapter()


def get_transport_factors_cache():
    from transports.adapters.cache import TransportFactorsCache

    return TransportFactorsCache()


class ModeSerializer(serializers.Serializer):
    mode = serializers.ChoiceField(choices=BudgetTransportConfig.Mode.choices)


class RouteSerializer(serializers.Serializer):
    service_id = serializers.IntegerField()
    item_code = serializers.CharField(max_length=100)
    origin = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    supplier_location_id = serializers.IntegerField(min_value=1, required=False, allow_null=True, default=None)
    destination = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    km_ln = serializers.DecimalField(12, 3, min_value=Decimal("0"), required=False, default=Decimal("0"))
    km_rp = serializers.DecimalField(12, 3, min_value=Decimal("0"), required=False, default=Decimal("0"))
    km_pv = serializers.DecimalField(12, 3, min_value=Decimal("0"), required=False, default=Decimal("0"))
    km_fo = serializers.DecimalField(12, 3, min_value=Decimal("0"), required=False, default=Decimal("0"))


class RoutesSerializer(serializers.Serializer):
    routes = RouteSerializer(many=True, allow_empty=False)


def _issue(issue) -> dict:
    return {
        "code": issue.code,
        "severity": issue.severity,
        "entity": issue.entity,
        "entity_id": issue.entity_id,
        "message": issue.message,
    }


def _route(route) -> dict | None:
    if route is None:
        return None
    return {
        "origin": route.origin,
        "supplier_location_id": route.supplier_location_id,
        "destination": route.destination,
        **{f"km_{via.lower()}": route.distance(via) for via in VIAS},
        "total_km": route.total_km,
    }


def _report_response(budget: Budget, *, refresh: bool = False, http_status=status.HTTP_200_OK):
    report, issues = build_budget_report(
        budget,
        get_transport_factors(),
        get_transport_factors_cache(),
        refresh=refresh,
    )
    critical = any(issue.severity == "CRITICAL" for issue in issues)
    imported = (
        BudgetComposition.objects.filter(budget=budget, transport_parent__isnull=False)
        .select_related("service", "transport_parent")
        .order_by("service__label", "label")
    )

    descriptions = {summary.transport_code: summary.transport_description for summary in report.transports}
    data = {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "mode": transport_mode(budget.pk),
        "mass_unit": "t",
        "distance_unit": "km",
        "complete": not critical,
        "services": [
            {
                "service_id": item.service.id,
                "label": item.service.label,
                "code": item.service.code,
                "description": item.service.description,
                "unit": item.service.unit,
                "quantity": item.service.quantity,
                "items": [
                    {
                        "item_code": line.item_code,
                        "item_description": line.item_description,
                        "item_unit": line.item_unit,
                        "item_group": line.item_group,
                        "mass_per_unit": line.mass_per_unit,
                        "mass": line.mass,
                        "route": _route(line.route),
                        "momentum": line.momentum,
                        "dmt": line.dmt,
                        "transports": [
                            {
                                "via": transport.via,
                                "transport_code": transport.transport_code,
                                "transport_description": transport.transport_description,
                                "transport_unit": transport.transport_unit,
                                "factor": transport.factor,
                                "mass": transport.mass,
                                "km": transport.km,
                                "momentum": transport.momentum,
                            }
                            for transport in line.transports
                        ],
                    }
                    for line in item.items
                ],
            }
            for item in report.services
        ],
        "materials": [
            {
                "item_code": material.item_code,
                "item_description": material.item_description,
                "item_unit": material.item_unit,
                "item_group": material.item_group,
                "mass": material.mass,
                "momentum": material.momentum,
                "dmt": material.dmt,
                "services": material.services,
                "services_without_route": material.services_without_route,
            }
            for material in report.materials
        ],
        "transports": [
            {
                "transport_code": summary.transport_code,
                "transport_description": summary.transport_description,
                "transport_unit": summary.transport_unit,
                "via": summary.via,
                "momentum": summary.momentum,
            }
            for summary in report.transports
        ],
        "transport_compositions": [
            {
                "id": item.pk,
                "service_id": item.service_id,
                "service_label": item.service.label,
                "service_code": item.service.code,
                "label": item.label,
                "composition_id": item.composition_id,
                "transport_description": descriptions.get(item.composition_id, ""),
                "reference_base_date": item.reference_base_date.isoformat(),
                "factor": item.factor,
                "momentum": (item.factor * item.service.quantity).quantize(Decimal("0.000001")),
                "parent_id": item.transport_parent_id,
                "parent_label": item.transport_parent.label,
                "parent_composition_id": item.transport_parent.composition_id,
            }
            for item in imported
        ],
        "issues": [_issue(issue) for issue in issues],
    }
    return Response(_decimals_as_strings(data), status=http_status), report, critical


def _finalized():
    return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)


@api_view(["GET", "PATCH"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetTransportScope])
def budget_transports(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)

    if request.method == "PATCH":
        if budget.status == Budget.Status.FINALIZED:
            return _finalized()
        serializer = ModeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mode = serializer.validated_data["mode"]
        with transaction.atomic():
            BudgetTransportConfig.objects.update_or_create(budget=budget, defaults={"mode": mode})
            if mode == BudgetTransportConfig.Mode.EMBEDDED:
                remove_transport_compositions(budget)

    refresh = (request.query_params.get("refresh") or "").lower() in ("1", "true")
    return _report_response(budget, refresh=refresh)[0]


@api_view(["PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetTransportScope])
def budget_transport_routes(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()

    serializer = RoutesSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    routes = serializer.validated_data["routes"]

    service_ids = set(
        BudgetService.objects.filter(budget=budget, generated_transport_code="").values_list("pk", flat=True)
    )
    unknown = sorted({route["service_id"] for route in routes} - service_ids)
    if unknown:
        return Response(
            {"routes": [f"Serviço(s) {unknown} não pertencem ao orçamento ou são de transporte."]},
            status=status.HTTP_400_BAD_REQUEST,
        )

    location_ids = {route["supplier_location_id"] for route in routes} - {None}
    locations = SupplierLocation.objects.filter(pk__in=location_ids, active=True).in_bulk()
    missing = sorted(location_ids - set(locations))
    if missing:
        return Response(
            {"routes": [f"Local(is) de fornecimento {missing} não encontrado(s) ou inativo(s)."]},
            status=status.HTTP_400_BAD_REQUEST,
        )

    with transaction.atomic():
        for route in routes:
            values = {name: route[name] for name in ("origin", "destination", *KM_FIELDS)}
            location = locations.get(route["supplier_location_id"])
            values["supplier_location"] = location
            if location is not None and not values["origin"].strip():
                # Sem texto, a origem é o nome do local escolhido.
                values["origin"] = f"{location.name} — {location.municipality}/{location.state}"[:200]
            empty = location is None and not values["origin"] and not values["destination"] and not any(
                values[name] for name in KM_FIELDS
            )
            if empty:
                ServiceTransportRoute.objects.filter(
                    service_id=route["service_id"], item_code=route["item_code"]
                ).delete()
            else:
                ServiceTransportRoute.objects.update_or_create(
                    service_id=route["service_id"],
                    item_code=route["item_code"],
                    defaults=values,
                )

    return _report_response(budget)[0]


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetTransportScope])
def budget_transport_services(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if transport_mode(budget.pk) != BudgetTransportConfig.Mode.SERVICES:
        return Response(
            {"detail": "Mude o modo de transporte para SERVICES antes de importar as composições de transporte."},
            status=status.HTTP_409_CONFLICT,
        )

    response, report, critical = _report_response(budget)
    if critical:
        response.status_code = status.HTTP_409_CONFLICT
        return response

    import_transport_compositions(budget, get_transport_factors(), get_transport_factors_cache())
    return _report_response(budget)[0]


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetTransportScope])
def budget_composition_transport(request, budget_id, composition_id):
    """Transporte de uma composição do orçamento: item × via, fator, km da
    rota do serviço, preço do transporte e custo por unidade. No modo
    EMBEDDED esse custo entra no custo unitário da composição; no modo
    SERVICES fica só como referência (o transporte vai em composições
    próprias no serviço)."""

    budget = get_object_or_404(Budget, pk=budget_id)
    service_id = request.query_params.get("service_id") or None
    if service_id is not None and not str(service_id).isdigit():
        return Response({"service_id": ["Informe um número."]}, status=status.HTTP_400_BAD_REQUEST)
    try:
        detail = composition_transport_detail(
            budget,
            composition_id,
            service_id=int(service_id) if service_id else None,
            reference_base_date=request.query_params.get("reference_base_date") or None,
            port=get_transport_factors(),
            cache=get_transport_factors_cache(),
        )
    except CompositionNotInBudget:
        return Response(
            {"detail": f"A composição {composition_id} não está nos serviços deste orçamento."},
            status=status.HTTP_404_NOT_FOUND,
        )
    detail["issues"] = [_issue(issue) for issue in detail["issues"]]
    return Response(_decimals_as_strings(detail))
