"""UC-16: mobilização e desmobilização de equipamentos do orçamento.

GET budgets/<id>/mobilization   relatório (refresh=true recalcula a
                                valorização das composições)
PUT budgets/<id>/mobilization   grava a rota, as velocidades e os
                                equipamentos; devolve o relatório:
    {"origin": "Base de Sobradinho", "supplier_location_id": null,
     "destination": "Obra", "km_ln": "0", "km_rp": "12", "km_pv": "85",
     "speed_ln": "15", "speed_rp": "25", "speed_pv": "40",
     "loading_hours": "1", "default_transporter_code": "E9665",
     "equipments": [{"code": "E9524", "quantity": 2,
                     "mode": "TRANSPORTED", "transporter_code": "E9666"},
                    {"code": "E9571", "default": true}]}
    Todos os campos são opcionais: o que não vier fica como está.
    "default": true volta o equipamento aos padrões (quantidade 1, modo
    pela descrição, transportador do orçamento).

Gravar também cria ou atualiza a composição própria da mobilização
(veículos autopropelidos e transportadores, mobilization/compositions.py)
e, na primeira vez, a põe num serviço novo com quantidade 1 e fator 1 e no
primeiro plano de trabalho. A resposta traz o bloco "composition".

O cálculo está em mobilization/domain/calculation.py. Orçamento
finalizado não muda (409).
"""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.abc_views import _decimals_as_strings, get_composition_inputs, get_composition_inputs_cache
from app.api.budget_permissions import _MethodScope
from app.models import Budget, BudgetComposition, BudgetService
from mobilization import compositions as mobilization_compositions
from mobilization.application import MobilizationReport, build_report, settings_for
from mobilization.domain import calculation
from mobilization.models import MobilizationComposition, MobilizationEquipment
from security.access import principal
from occurrences.models import SupplierLocation
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."
EQUIPMENT_CODE = r"^E\d{4}$"


class HasBudgetMobilizationScope(_MethodScope):
    method_scopes = {"GET": "budgets:budgets:read", "PUT": "budgets:budgets:update"}


def get_equipment_prices():
    """Porta dos custos horários do pricebook (trocada nos testes)."""
    from mobilization.adapters.pricebook_equipment import PricebookEquipmentPriceAdapter

    return PricebookEquipmentPriceAdapter()


def _km():
    return serializers.DecimalField(12, 3, min_value=Decimal("0"), required=False)


def _speed():
    return serializers.DecimalField(6, 2, min_value=Decimal("0.01"), required=False)


class EquipmentSerializer(serializers.Serializer):
    code = serializers.RegexField(EQUIPMENT_CODE)
    default = serializers.BooleanField(required=False, default=False)
    quantity = serializers.IntegerField(min_value=0, max_value=999, required=False, default=1)
    mode = serializers.ChoiceField(choices=calculation.MODES, required=False)
    transporter_code = serializers.RegexField(EQUIPMENT_CODE, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not attrs["default"] and "mode" not in attrs:
            raise serializers.ValidationError({"mode": ["Informe o modo ou default: true."]})
        return attrs


class MobilizationSerializer(serializers.Serializer):
    origin = serializers.CharField(max_length=200, allow_blank=True, required=False)
    supplier_location_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    destination = serializers.CharField(max_length=200, allow_blank=True, required=False)
    km_ln = _km()
    km_rp = _km()
    km_pv = _km()
    speed_ln = _speed()
    speed_rp = _speed()
    speed_pv = _speed()
    loading_hours = serializers.DecimalField(8, 4, min_value=Decimal("0"), required=False)
    default_transporter_code = serializers.RegexField(EQUIPMENT_CODE, required=False)
    equipments = EquipmentSerializer(many=True, required=False)

    def validate_equipments(self, value):
        codes = [item["code"] for item in value]
        repeated = sorted({code for code in codes if codes.count(code) > 1})
        if repeated:
            raise serializers.ValidationError(f"Equipamento(s) repetido(s): {', '.join(repeated)}.")
        return value


def _load_budget(budget_id) -> Budget:
    return get_object_or_404(
        Budget.objects.prefetch_related(
            Prefetch(
                "services",
                queryset=BudgetService.objects.prefetch_related(
                    Prefetch("compositions", queryset=BudgetComposition.objects.order_by("label"))
                ),
            )
        ),
        pk=budget_id,
    )


def _issue(issue) -> dict:
    return {
        "code": issue.code,
        "severity": issue.severity,
        "entity": issue.entity,
        "entity_id": issue.entity_id,
        "message": issue.message,
    }


def _transporter(item) -> dict | None:
    if item is None:
        return None
    return {"code": item.code, "description": item.description, "productive_price": item.productive_price}


KM_PLACES = Decimal("0.001")
SPEED_PLACES = Decimal("0.01")
HOUR_PLACES = Decimal("0.0001")


def _q(value, places: Decimal) -> Decimal:
    """Mesmas casas gravado ou não (o padrão de um registro novo vem sem elas)."""
    return Decimal(value).quantize(places)


def _data(budget: Budget, report: MobilizationReport) -> dict:
    settings = report.settings
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "monetary_base_date": budget.monetary_base_date.isoformat(),
        "complete": report.total_cost is not None,
        "route": {
            "origin": settings.origin,
            "supplier_location_id": settings.supplier_location_id,
            "destination": settings.destination,
            "km_ln": _q(settings.km_ln, KM_PLACES),
            "km_rp": _q(settings.km_rp, KM_PLACES),
            "km_pv": _q(settings.km_pv, KM_PLACES),
            "total_km": _q(report.route.total_km, KM_PLACES),
            "speed_ln": _q(settings.speed_ln, SPEED_PLACES),
            "speed_rp": _q(settings.speed_rp, SPEED_PLACES),
            "speed_pv": _q(settings.speed_pv, SPEED_PLACES),
            "loading_hours": _q(settings.loading_hours, HOUR_PLACES),
            "one_way_hours": report.route.one_way_hours,
        },
        "default_transporter_code": settings.default_transporter_code,
        "transporters": [_transporter(item) for item in report.transporters],
        "equipments": [
            {
                "code": line.code,
                "description": line.description,
                "productive_price": line.productive_price,
                "unproductive_price": line.unproductive_price,
                "composition_codes": list(line.composition_codes),
                "quantity": line.quantity,
                "mode": line.mode,
                "default": line.default,
                "transporter": _transporter(line.transporter),
                "transporter_hours": line.cost.transporter_hours,
                "equipment_hours": line.cost.equipment_hours,
                "trip_cost": line.cost.trip_cost,
                "mobilization_cost": line.cost.mobilization_cost,
                "demobilization_cost": line.cost.demobilization_cost,
                "total_cost": line.cost.total_cost,
            }
            for line in report.equipments
        ],
        "mobilization_cost": report.mobilization_cost,
        "demobilization_cost": report.demobilization_cost,
        "total_cost": report.total_cost,
        "issues": [_issue(issue) for issue in report.issues],
        "cache": {
            "hits": report.cache.hits,
            "misses": report.cache.misses,
            "refreshed": report.cache.refreshed,
        },
    }


def _composition(budget: Budget, synced=None) -> dict | None:
    """A composição da mobilização no orçamento (criada ao gravar)."""
    if synced is not None:
        record, messages, created = synced.record, synced.messages, synced.created
    else:
        record = MobilizationComposition.objects.filter(budget=budget).select_related("main", "service").first()
        messages, created = [], False
    if record is None:
        return {"main_code": None, "service_id": None, "service_code": None, "created": False, "messages": messages}
    main = record.main
    service = record.service
    in_budget = service is not None and service.compositions.filter(composition_id=main.code).exists()
    return {
        "main_id": main.pk,
        "main_code": main.code,
        "description": main.description,
        "service_id": service.pk if service else None,
        "service_code": service.code if service else None,
        "in_budget": in_budget,
        "created": created,
        "updated_at": record.updated_at.isoformat(),
        "messages": messages,
    }


def _report(budget: Budget, *, refresh: bool = False) -> MobilizationReport:
    return build_report(
        budget,
        get_composition_inputs(),
        get_composition_inputs_cache(),
        get_equipment_prices(),
        refresh=refresh,
    )


def _report_response(budget: Budget, *, refresh: bool = False) -> Response:
    report = _report(budget, refresh=refresh)
    return Response(_decimals_as_strings({**_data(budget, report), "composition": _composition(budget)}))


@api_view(["GET", "PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetMobilizationScope])
def budget_mobilization(request, budget_id):
    budget = _load_budget(budget_id)

    if request.method == "GET":
        refresh = (request.query_params.get("refresh") or "").lower() in ("1", "true")
        return _report_response(budget, refresh=refresh)

    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)

    serializer = MobilizationSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = dict(serializer.validated_data)
    equipments = data.pop("equipments", None)

    location = None
    if "supplier_location_id" in data:
        location_id = data.pop("supplier_location_id")
        if location_id is not None:
            location = SupplierLocation.objects.filter(pk=location_id, active=True).first()
            if location is None:
                return Response(
                    {"supplier_location_id": [f"Local {location_id} não encontrado ou inativo."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        data["supplier_location"] = location

    with transaction.atomic():
        settings = settings_for(budget)
        for name, value in data.items():
            setattr(settings, name, value)
        if location is not None and not (settings.origin or "").strip():
            # Sem texto, a origem é o nome do local escolhido.
            settings.origin = f"{location.name} — {location.municipality}/{location.state}"[:200]
        settings.save()

        for item in equipments or []:
            if item["default"]:
                MobilizationEquipment.objects.filter(budget=budget, equipment_code=item["code"]).delete()
                continue
            MobilizationEquipment.objects.update_or_create(
                budget=budget,
                equipment_code=item["code"],
                defaults={
                    "quantity": item["quantity"],
                    "mode": item["mode"],
                    "transporter_code": item["transporter_code"] if item["mode"] == calculation.TRANSPORTED else "",
                },
            )

    # A composição da mobilização (veículos autopropelidos e
    # transportadores) entra ou é atualizada no orçamento a cada gravação.
    report = _report(budget)
    synced = mobilization_compositions.sync(budget, report, user_id=principal(request).user_id)
    return Response(_decimals_as_strings({**_data(budget, report), "composition": _composition(budget, synced)}))
