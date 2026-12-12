"""UC-10: transportes do orçamento.

GET   budgets/<id>/transports           relatório auxiliar (refresh=true
                                        recalcula os fatores)
PATCH budgets/<id>/transports           {"mode": "EMBEDDED" | "SERVICES"}
PUT   budgets/<id>/transports/routes    grava rotas por serviço e item:
      {"routes": [{"service_id": 7, "item_code": "M0082",
                   "origin": "Areal Planalto", "destination": "Obra",
                   "km_ln": "2", "km_rp": "0", "km_pv": "35.5", "km_fo": "0"}]}
      Rota sem origem, destino e distâncias é apagada.
POST  budgets/<id>/transports/services  gera ou atualiza os serviços de
                                        transporte (só no modo SERVICES)

Os fatores de transporte vêm do composition-engine (t por unidade de cada
composição, todos os níveis) e ficam em cache por composição e data-base.

Modo EMBEDDED (padrão, como no SICRO): o custo do transporte entra no custo
unitário das composições no cálculo do orçamento. Modo SERVICES: as
composições ficam sem transporte e o orçamento recebe um serviço por
composição de transporte, com quantidade = momento (t·km). Voltar para
EMBEDDED apaga os serviços gerados.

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
from app.models import Budget, BudgetService
from security.authentication import ManifoldJWTAuthentication
from transports.application import (
    build_budget_report,
    generate_transport_services,
    remove_generated_services,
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
    generated = BudgetService.objects.filter(budget=budget).exclude(generated_transport_code="")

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
        "generated_services": [
            {
                "service_id": service.pk,
                "label": service.label,
                "code": service.code,
                "description": service.description,
                "unit": service.unit,
                "quantity": service.quantity,
            }
            for service in generated.order_by("label")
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
                remove_generated_services(budget)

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

    with transaction.atomic():
        for route in routes:
            values = {name: route[name] for name in ("origin", "destination", *KM_FIELDS)}
            empty = not values["origin"] and not values["destination"] and not any(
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
            {"detail": "Mude o modo de transporte para SERVICES antes de gerar os serviços."},
            status=status.HTTP_409_CONFLICT,
        )

    response, report, critical = _report_response(budget)
    if critical:
        response.status_code = status.HTTP_409_CONFLICT
        return response

    generate_transport_services(budget, report)
    return _report_response(budget)[0]
