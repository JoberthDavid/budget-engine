"""UC-11: materiais asfálticos do orçamento.

GET   budgets/<id>/asphalt-materials          preço posto na obra de cada
                                              material SICRO com preço da
                                              ANP, por origem, e a adotada
PATCH budgets/<id>/asphalt-materials          {"budget_bdi_id", "adjustment_index_id",
                                               "destination", "destination_latitude",
                                               "destination_longitude", "route_factor"}
POST  budgets/<id>/asphalt-materials/compositions
      {"material_code", "kind": "ACQUISITION" | "TRANSPORT", "factor",
       "budget_bdi_id", e "service_id" ou
       "new_service": {"code", "description", "unit", "quantity"}}:
      cria (ou atualiza) "Aquisição de <material>" (o material) ou
      "Transporte de <material>" (o transporte calculado da origem
      adotada) e a põe no serviço com o fator e o BDI
      (asphalt/compositions.py)
PUT   budgets/<id>/asphalt-materials/routes   km de cada origem até a obra:
      {"routes": [{"origin_id": 3, "km_ln": "0", "km_rp": "12",
                   "km_pv": "180.5", "km_fo": "0"}]}
      Rota sem distâncias é apagada.

Por material e origem (asphalt/domain.py):

    preço ANP (R$/t, UF da origem, último mês até a data-base) × reajuste
      ÷ (1 − ICMS da UF da origem) × (1 + BDI)          = preço com tributos
    Σ km × custo do transporte do SICRO (R$/t·km) × t por unidade
      ÷ (1 − ICMS) × (1 + BDI)                          = frete com tributos
    preço com tributos + frete com tributos             = posto na obra

Adotada: a origem de menor preço posto na obra entre as que têm distância.

Sugestão de km: com as coordenadas da obra e as da origem (refinarias
importadas de shapefile), straight_km = distância em linha reta
(haversine) e suggested_km = straight_km × fator de sinuosidade (1,30 por
padrão). É só sugestão: os km que valem são os gravados nas rotas.
As origens (refinarias e distribuidoras) e o ICMS por UF são cadastrados no
admin do pricebook-engine; as rotas guardam o id da origem de lá. Todas as respostas devolvem a tela
atualizada. Orçamento finalizado não muda (409).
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

from app.api.budget_permissions import _MethodScope
from app.models import Budget
from asphalt import application
from asphalt.application import build_report, composition_price, get_config
from asphalt.domain import VIAS, suggested_km
from asphalt import compositions as asphalt_compositions
from asphalt.models import AsphaltComposition, AsphaltOriginRoute
from bdi.models import BudgetBDI
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."
KM_FIELDS = tuple(f"km_{via.lower()}" for via in VIAS)
KM = {"max_digits": 12, "decimal_places": 3, "min_value": Decimal("0"), "required": False, "default": Decimal("0")}


class HasBudgetAsphaltScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "PATCH": "budgets:budgets:update",
        "PUT": "budgets:budgets:update",
        "POST": "budgets:budgets:update",
    }


class ConfigSerializer(serializers.Serializer):
    budget_bdi_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    adjustment_index_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    destination = serializers.CharField(max_length=200, required=False, allow_blank=True)
    destination_latitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal("-90"), max_value=Decimal("90"),
        required=False, allow_null=True,
    )
    destination_longitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal("-180"), max_value=Decimal("180"),
        required=False, allow_null=True,
    )
    route_factor = serializers.DecimalField(
        max_digits=4, decimal_places=2, min_value=Decimal("1"), max_value=Decimal("3"), required=False
    )
    # Composição de transporte do SICRO por via (7 dígitos); vazio = a do SICRO.
    transport_ln = serializers.RegexField(r"^(\d{7})?$", required=False, allow_blank=True)
    transport_rp = serializers.RegexField(r"^(\d{7})?$", required=False, allow_blank=True)
    transport_pv = serializers.RegexField(r"^(\d{7})?$", required=False, allow_blank=True)
    transport_fo = serializers.RegexField(r"^(\d{7})?$", required=False, allow_blank=True)

    def validate(self, attrs):
        has_lat = "destination_latitude" in attrs
        has_lon = "destination_longitude" in attrs
        if has_lat != has_lon or (
            has_lat and (attrs["destination_latitude"] is None) != (attrs["destination_longitude"] is None)
        ):
            raise serializers.ValidationError(
                {"destination_latitude": ["Informe latitude e longitude da obra juntas."]}
            )
        return attrs


class ProductMappingSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(min_value=1, allow_null=True)
    product_name = serializers.CharField(max_length=200, required=False, allow_blank=True)


class RouteSerializer(serializers.Serializer):
    origin_id = serializers.IntegerField(min_value=1)
    km_ln = serializers.DecimalField(**KM)
    km_rp = serializers.DecimalField(**KM)
    km_pv = serializers.DecimalField(**KM)
    km_fo = serializers.DecimalField(**KM)


class RoutesSerializer(serializers.Serializer):
    routes = RouteSerializer(many=True, allow_empty=False)


def _text(value):
    return None if value is None else str(value)


def _date(value):
    return None if value is None else value.isoformat()


def _destination(config):
    if config.destination_latitude is None or config.destination_longitude is None:
        return None
    return config.destination_latitude, config.destination_longitude


def _origin(origin, destination=None, factor=Decimal("1.30")) -> dict:
    straight, suggested = suggested_km(origin, destination, factor)
    return {
        "id": origin.id,
        "name": origin.name,
        "kind": origin.kind,
        "latitude": _text(origin.latitude),
        "longitude": _text(origin.longitude),
        "straight_km": _text(straight),
        "suggested_km": _text(suggested),
        "municipality": origin.municipality,
        "uf": origin.uf,
        "product_ids": list(origin.product_ids),
        **{f"km_{via.lower()}": _text(origin.km.get(via) or Decimal(0)) for via in VIAS},
        "total_km": _text(sum((origin.km.get(via) or Decimal(0)) for via in VIAS)),
    }


def _result(item) -> dict:
    return {
        "origin_id": item.origin.id,
        "icms": _text(item.icms),
        "anp_month": _date(item.anp_month),
        "anp_locality": item.anp_locality,
        "anp_price": _text(item.anp_price),
        "adjustment_factor": _text(item.adjustment_factor),
        "adjusted_price": _text(item.adjusted_price),
        "price_with_taxes": _text(item.price_with_taxes),
        "freight_lines": [
            {
                "via": line.via,
                "km": _text(line.km),
                "transport_code": line.transport_code,
                "transport_description": line.transport_description,
                "unit_cost": _text(line.unit_cost),
                "cost": _text(line.cost),
            }
            for line in item.freight_lines
        ],
        "freight": _text(item.freight),
        "freight_with_taxes": _text(item.freight_with_taxes),
        "delivered_price": _text(item.delivered_price),
        "adopted": item.adopted,
        "error": item.error,
    }


def _composition(material, substitution) -> dict:
    """Preço do material nas composições (ANP + ICMS, sem BDI e frete) e a
    substituição do item do SICRO, se houver."""
    price = composition_price(material)
    return {
        "composition_price": _text(price.price),
        "composition_origin": price.origin_name,
        "composition_error": price.error,
        "substitution": None if substitution is None else {
            "id": substitution.pk,
            "code": substitution.code,
            "description": substitution.description,
            "source": substitution.source,
        },
    }


def _own_item(item, used: dict[str, list[int]]) -> dict | None:
    if item is None:
        return None
    return {
        "id": item.pk,
        "code": item.code,
        "description": item.description,
        # Serviços do orçamento (id) em que a composição está.
        "service_ids": used.get(item.code, []),
    }


def _own_composition(record, used: dict[str, list[int]]) -> dict | None:
    """Composições próprias criadas para o material nesta tela."""
    if record is None:
        return None
    return {
        "id": record.pk,
        "acquisition": _own_item(record.acquisition, used),
        "transport": _own_item(record.transport, used),
        # Antiga principal "Fornecimento e transporte" (não é mais criada).
        "combined": _own_item(record.combined, used),
        "origin_id": record.origin_id,
        "origin_name": record.origin_name,
    }


def _response(budget: Budget, http_status=status.HTTP_200_OK, extra: dict | None = None) -> Response:
    report = build_report(budget)
    records = {
        row.material_code: row
        for row in AsphaltComposition.objects.filter(budget=budget).select_related(
            "acquisition", "transport", "combined"
        )
    }
    own_codes = [
        item.code
        for row in records.values()
        for item in (row.acquisition, row.transport, row.combined)
        if item is not None
    ]
    used: dict[str, list[int]] = {}
    for code, service_id in budget.compositions.filter(
        composition_id__in=own_codes
    ).values_list("composition_id", "service_id").order_by("service_id"):
        used.setdefault(code, []).append(service_id)
    # Substituição do material do SICRO no orçamento (Cotações ou esta tela).
    substitutions = {row.sicro_code: row for row in budget.input_substitutions.filter(group="MA")}
    bdis = BudgetBDI.objects.filter(budget=budget).select_related("bdi").order_by("pk")
    data = {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "uf": budget.source_file_uf,
        "monetary_base_date": _date(budget.monetary_base_date),
        "target_month": _date(report.target),
        "config": {
            "budget_bdi_id": report.config.budget_bdi_id,
            "adjustment_index_id": report.config.adjustment_index_id,
            "destination": report.config.destination,
            "destination_latitude": _text(report.config.destination_latitude),
            "destination_longitude": _text(report.config.destination_longitude),
            "route_factor": _text(report.config.route_factor),
            "material_products": report.config.material_products,
            **{f"transport_{via.lower()}": getattr(report.config, f"transport_{via.lower()}") for via in VIAS},
        },
        # Transporte escolhido no orçamento, por via, com a descrição do SICRO.
        "transports": [
            {"via": item.via, "code": item.code, "description": item.description}
            for item in report.transports.values()
        ],
        "transport_reference_date": report.transport_reference,
        "bdi": None if report.bdi is None else {
            "budget_bdi_id": report.bdi.budget_bdi_id,
            "name": report.bdi.name,
            "factor": _text(report.bdi.factor),
            "percent": _text(report.bdi.percent),
        },
        "budget_bdis": [{"id": link.pk, "name": link.bdi.name} for link in bdis],
        "adjustment_index": None if report.series is None else {
            "id": report.series.id,
            "name": report.series.name,
            "label": report.series.label,
        },
        "origins": [
            _origin(origin, _destination(report.config), report.config.route_factor) for origin in report.origins
        ],
        "materials": [
            {
                "code": material.material.code,
                "description": material.material.description,
                "unit": material.material.unit,
                "anp_product_id": material.material.anp_product_id,
                "anp_product_name": material.material.anp_product_name,
                "adopted_origin_id": material.adopted.origin.id if material.adopted else None,
                "adopted_price": _text(material.adopted.delivered_price) if material.adopted else None,
                **_composition(material, substitutions.get(material.material.code)),
                "own_composition": _own_composition(records.get(material.material.code), used),
                "origins": [_result(item) for item in material.origins],
            }
            for material in report.materials
        ],
        "messages": report.messages + _suggestion_messages(report),
        **(extra or {}),
    }
    return Response(data, status=http_status)


def _suggestion_messages(report) -> list[str]:
    with_coordinates = any(origin.latitude is not None for origin in report.origins)
    if with_coordinates and _destination(report.config) is None:
        return ["Informe as coordenadas da obra para sugerir os km até as origens com coordenadas (refinarias)."]
    return []


def _finalized(budget: Budget) -> Response | None:
    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)
    return None


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetAsphaltScope])
def budget_asphalt_products(request, budget_id: int):
    get_object_or_404(Budget, pk=budget_id)
    search = (request.query_params.get("search") or "").strip()
    if len(search) < 2:
        return Response([])
    try:
        return Response(application.get_asphalt_prices().products(search))
    except PricebookError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)


@api_view(["GET", "PATCH"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetAsphaltScope])
def budget_asphalt_materials(request, budget_id: int):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "GET":
        return _response(budget)

    if (blocked := _finalized(budget)) is not None:
        return blocked
    serializer = ConfigSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    config = get_config(budget)
    if "budget_bdi_id" in data:
        link_id = data["budget_bdi_id"]
        if link_id is not None and not BudgetBDI.objects.filter(pk=link_id, budget=budget).exists():
            return Response(
                {"budget_bdi_id": [f"O BDI {link_id} não está vinculado a este orçamento."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        config.budget_bdi_id = link_id
    if "adjustment_index_id" in data:
        config.adjustment_index_id = data["adjustment_index_id"]
    if "destination" in data:
        config.destination = data["destination"]
    if "destination_latitude" in data:
        config.destination_latitude = data["destination_latitude"]
        config.destination_longitude = data["destination_longitude"]
    if "route_factor" in data:
        config.route_factor = data["route_factor"]
    for via in VIAS:
        name = f"transport_{via.lower()}"
        if name in data:
            setattr(config, name, data[name])
    if "material_products" in data:
        mappings = dict(config.material_products or {})
        for code, mapping in data["material_products"].items():
            if mapping["product_id"] is None:
                mappings.pop(code, None)
            else:
                mappings[code] = {
                    "product_id": mapping["product_id"],
                    "product_name": mapping.get("product_name", ""),
                }
        config.material_products = mappings
    config.save()
    return _response(budget)


@api_view(["PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetAsphaltScope])
def budget_asphalt_routes(request, budget_id: int):
    budget = get_object_or_404(Budget, pk=budget_id)
    if (blocked := _finalized(budget)) is not None:
        return blocked
    serializer = RoutesSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    routes = serializer.validated_data["routes"]

    # Apagar (sem km) vale também para origem que saiu do pricebook-engine.
    ids = {route["origin_id"] for route in routes if any(route[name] > 0 for name in KM_FIELDS)}
    if ids:
        try:
            known = {origin.id for origin in application.get_asphalt_prices().origins()}
        except PricebookError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        unknown = sorted(ids - known)
        if unknown:
            return Response(
                {"routes": [f"Origem não cadastrada no pricebook-engine: {', '.join(map(str, unknown))}."]},
                status=status.HTTP_400_BAD_REQUEST,
            )

    with transaction.atomic():
        for route in routes:
            km = {name: route[name] for name in KM_FIELDS}
            if not any(value > 0 for value in km.values()):
                AsphaltOriginRoute.objects.filter(budget=budget, origin_id=route["origin_id"]).delete()
                continue
            AsphaltOriginRoute.objects.update_or_create(
                budget=budget, origin_id=route["origin_id"], defaults=km
            )
    return _response(budget)


class NewServiceSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=255)
    unit = serializers.CharField(max_length=20)
    quantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal("0"),
                                        required=False, default=Decimal("0"))


class CompositionCreateSerializer(serializers.Serializer):
    material_code = serializers.CharField(max_length=20)
    kind = serializers.ChoiceField(choices=asphalt_compositions.KINDS)
    factor = serializers.DecimalField(max_digits=20, decimal_places=6)
    budget_bdi_id = serializers.IntegerField(min_value=1)
    service_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    new_service = NewServiceSerializer(required=False, allow_null=True)

    def validate_factor(self, value):
        if value <= 0:
            raise serializers.ValidationError("O fator precisa ser maior que zero.")
        return value

    def validate(self, attrs):
        if bool(attrs.get("service_id")) == bool(attrs.get("new_service")):
            raise serializers.ValidationError({"service_id": ["Escolha um serviço do orçamento ou crie um novo."]})
        return attrs


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetAsphaltScope])
def budget_asphalt_compositions(request, budget_id: int):
    budget = get_object_or_404(Budget.objects.select_related("project"), pk=budget_id)
    if (blocked := _finalized(budget)) is not None:
        return blocked
    serializer = CompositionCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if not BudgetBDI.objects.filter(pk=data["budget_bdi_id"], budget=budget).exists():
        return Response({"budget_bdi_id": ["O BDI informado não pertence a este orçamento."]},
                        status=status.HTTP_400_BAD_REQUEST)
    service = None
    new_service = data.get("new_service")
    if data.get("service_id"):
        service = budget.services.filter(pk=data["service_id"]).first()
        if service is None:
            return Response({"service_id": ["O serviço informado não pertence a este orçamento."]},
                            status=status.HTTP_400_BAD_REQUEST)
    elif budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
        # A quantidade vem da soma dos planos de trabalho.
        new_service = {**new_service, "quantity": Decimal("0")}
    try:
        created = asphalt_compositions.create(
            budget,
            data["material_code"].strip().upper(),
            kind=data["kind"],
            service=service,
            new_service=new_service,
            factor=data["factor"],
            budget_bdi_id=data["budget_bdi_id"],
            user_id=principal(request).user_id,
        )
    except PricebookError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
    except asphalt_compositions.AsphaltCompositionError as exc:
        code = status.HTTP_409_CONFLICT if exc.conflict else status.HTTP_400_BAD_REQUEST
        return Response({"detail": exc.message}, status=code)
    record = created.record
    return _response(budget, status.HTTP_201_CREATED, extra={"created": {
        "material_code": record.material_code,
        "kind": created.kind,
        "id": created.item.pk,
        "code": created.item.code,
        "description": created.item.description,
        "service_id": created.service.pk if created.service else None,
        "budget_composition_id": created.budget_composition.pk if created.budget_composition else None,
        "warnings": created.warnings,
    }})
