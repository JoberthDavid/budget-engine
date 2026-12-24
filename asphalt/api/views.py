"""UC-11: materiais asfálticos do orçamento.

GET   budgets/<id>/asphalt-materials          preço posto na obra de cada
                                              produto da ANP vinculado no
                                              orçamento (products), por origem,
                                              e a adotada; os materiais do SICRO
                                              vinculados (materials), com o
                                              preço nas composições
PATCH budgets/<id>/asphalt-materials          {"budget_bdi_id", "index_cap_id",
                                               "index_adp_id", "index_emulsion_id",
                                               "index_transport_id", "pis_percent",
                                               "cofins_percent", "destination",
                                               "destination_uf", "icms_regime",
                                               "destination_latitude",
                                               "destination_longitude", "route_factor"}
POST  budgets/<id>/asphalt-materials/compositions
      {"material_code", "kind": "ACQUISITION" | "TRANSPORT", "factor",
       "budget_bdi_id", e "service_id" ou
       "new_service": {"code", "description", "unit", "quantity"}}:
      cria (ou atualiza) "Aquisição de <descrição da ANP>" (o material)
      ou "Transporte de <descrição da ANP>" (o frete da portaria da
      origem adotada) e a põe no serviço com o fator e o BDI
      (asphalt/compositions.py)
PUT   budgets/<id>/asphalt-materials/routes   km de cada origem até a obra:
      {"routes": [{"origin_id": 3, "km_ln": "0", "km_rp": "12",
                   "km_pv": "180.5", "km_fo": "0", "toll": "4.20"}]}
      (toll: pedágio em R$/t). Rota sem distâncias é apagada.

O vínculo material SICRO → produto ANP é do usuário (app anp,
budgets/<id>/anp-materials). Por produto da ANP e origem, pela Portaria
DNIT 1977/2017 (asphalt/domain.py):

    preço ANP (R$/t, UF da origem) × índice setorial (CAP, ADP, emulsão)
      ÷ (1 − ICMS − PIS − COFINS) × fator do BDI         = aquisição com BDI
    (26,939 + 0,253 D_pav + 0,299 D_rp + 0,412 D_ln) × índice de
      Pavimentação (07/2014 → data-base) + pedágio
      ÷ (1 − ICMS) × fator do BDI                         = transporte com BDI
    aquisição com BDI + transporte com BDI                = posto na obra

Adotada: a origem de menor preço posto na obra entre as que servem para o
produto (art. 4º) e têm distância.

Sugestão de km: com as coordenadas da obra e as da origem (refinarias
importadas de shapefile), straight_km = distância em linha reta
(haversine) e suggested_km = straight_km × fator de sinuosidade (1,30 por
padrão). É só sugestão: os km que valem são os gravados nas rotas.
ICMS: pela hipótese do orçamento (icms_regime: OBRA, USINA ou ORIGEM), lida
no grafo origem → destino do pricebook-engine, na aquisição e no frete; a UF
da obra é destination_uf (vazio = a UF do orçamento).
As origens (refinarias e distribuidoras) e o grafo do ICMS são cadastrados no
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
from asphalt.application import build_report, composition_price, freight_price, get_config
from asphalt.domain import ICMS_REGIMES, FAMILY_NAMES, FREIGHT_BASE_MONTH, FREIGHT_COEFFICIENTS, FREIGHT_FIXED, VIAS, suggested_km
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


PERCENT = {"max_digits": 6, "decimal_places": 3, "min_value": Decimal("0"), "max_value": Decimal("50"),
           "required": False}
INDEX_FIELDS = ("index_cap_id", "index_adp_id", "index_emulsion_id", "index_transport_id")


UFS = (
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA",
    "PB", "PR", "PE", "PI", "RN", "RS", "RJ", "RO", "RR", "SC", "SP", "SE", "TO",
)


class ConfigSerializer(serializers.Serializer):
    budget_bdi_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    # Séries do reajuste (vazio = pelo nome): CAP, ADP, emulsão e transporte.
    index_cap_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    index_adp_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    index_emulsion_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    index_transport_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    pis_percent = serializers.DecimalField(**PERCENT)
    cofins_percent = serializers.DecimalField(**PERCENT)
    destination = serializers.CharField(max_length=200, required=False, allow_blank=True)
    # UF da obra no grafo do ICMS; vazio = a UF do orçamento.
    destination_uf = serializers.ChoiceField(choices=[("", ""), *[(uf, uf) for uf in UFS]], required=False)
    icms_regime = serializers.ChoiceField(choices=list(ICMS_REGIMES), required=False)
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


class RouteSerializer(serializers.Serializer):
    origin_id = serializers.IntegerField(min_value=1)
    km_ln = serializers.DecimalField(**KM)
    km_rp = serializers.DecimalField(**KM)
    km_pv = serializers.DecimalField(**KM)
    km_fo = serializers.DecimalField(**KM)
    toll = serializers.DecimalField(**{**KM, "decimal_places": 4})


class RoutesSerializer(serializers.Serializer):
    routes = RouteSerializer(many=True, allow_empty=False)


def _text(value):
    return None if value is None else str(value)


def _date(value):
    return None if value is None else value.isoformat()


def _destination(budget):
    """O ponto do canteiro de obras do orçamento (app.site)."""
    from app.site import site_point

    return site_point(budget)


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
        "material_codes": list(origin.material_codes),
        **{f"km_{via.lower()}": _text(origin.km.get(via) or Decimal(0)) for via in VIAS},
        "total_km": _text(sum((origin.km.get(via) or Decimal(0)) for via in VIAS)),
        "toll": _text(origin.toll),
    }


def _result(item) -> dict:
    return {
        "origin_id": item.origin.id,
        "icms": _text(item.icms),
        "icms_route": item.icms_route,
        "icms_interstate": _text(item.icms_interstate),
        "icms_difal": _text(item.icms_difal),
        "tax_rate": _text(item.tax_rate),
        "anp_month": _date(item.anp_month),
        "anp_locality": item.anp_locality,
        "anp_price": _text(item.anp_price),
        "adjustment_factor": _text(item.adjustment_factor),
        "adjusted_price": _text(item.adjusted_price),
        "acquisition_price": _text(item.acquisition_price),
        "price_with_taxes": _text(item.price_with_taxes),
        "freight_lines": [
            {"via": line.via, "km": _text(line.km), "coefficient": _text(line.coefficient), "cost": _text(line.cost)}
            for line in item.freight_lines
        ],
        "freight_base": _text(item.freight_base),
        "freight_factor": _text(item.freight_factor),
        "toll": _text(item.toll),
        "freight": _text(item.freight),
        "freight_price": _text(item.freight_price),
        "freight_with_taxes": _text(item.freight_with_taxes),
        "delivered_price": _text(item.delivered_price),
        "eligible": item.eligible,
        "adopted": item.adopted,
        "error": item.error,
    }


def _series(series) -> dict | None:
    return None if series is None else {"id": series.id, "name": series.name, "label": series.label}


def _composition(linked, substitution) -> dict:
    """Preço do material nas composições (ANP + ICMS, sem BDI e frete) e a
    substituição do item do SICRO, se houver."""
    price = composition_price(linked)
    freight = freight_price(linked)
    return {
        "composition_price": _text(price.price),
        "composition_origin": price.origin_name,
        "composition_error": price.error,
        # Transporte (R$/t, com ICMS e sem BDI) da composição de transporte.
        "freight_price": _text(freight.price),
        "freight_origin": freight.origin_name,
        "freight_error": freight.error,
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
        "freight_item": None if record.freight_item is None else {
            "id": record.freight_item.pk, "code": record.freight_item.code,
            "description": record.freight_item.description,
        },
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
            "acquisition", "transport", "combined", "freight_item"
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
        # UF da obra adotada no grafo do ICMS (a da configuração ou a do orçamento).
        "destination_uf": report.destination_uf,
        "ufs": list(UFS),
        # Hipóteses de ICMS do comprador (obra, usina, interna da origem).
        "icms_regimes": [
            {"code": code, "label": label, "description": description}
            for code, (label, description) in ICMS_REGIMES.items()
        ],
        "monetary_base_date": _date(budget.monetary_base_date),
        "target_month": _date(report.target),
        "config": {
            "budget_bdi_id": report.config.budget_bdi_id,
            **{name: getattr(report.config, name) for name in INDEX_FIELDS},
            "pis_percent": _text(report.config.pis_percent),
            "cofins_percent": _text(report.config.cofins_percent),
            "destination": report.config.destination,
            "destination_uf": report.config.destination_uf,
            "icms_regime": report.config.icms_regime,
            # O ponto do canteiro de obras (o mesmo do canteiro e do NER).
            "destination_latitude": _text(budget.site_latitude),
            "destination_longitude": _text(budget.site_longitude),
            "route_factor": _text(report.config.route_factor),
        },
        # Séries em uso no reajuste (Portaria DNIT 1977/2017).
        "indexes": {
            "acquisition": {
                family: _series(report.acquisition_series.get(family)) for family in FAMILY_NAMES
            },
            "transport": _series(report.transport_series),
            "transport_factor": _text(report.transport_factor),
        },
        # Equações tarifárias da portaria (R$/t, 07/2014).
        "freight_equation": {
            "reference_month": _date(FREIGHT_BASE_MONTH),
            "fixed": _text(FREIGHT_FIXED),
            "coefficients": {via: _text(value) for via, value in FREIGHT_COEFFICIENTS.items()},
        },
        "families": [{"code": code, "name": name} for code, name in FAMILY_NAMES.items()],
        "bdi": None if report.bdi is None else {
            "budget_bdi_id": report.bdi.budget_bdi_id,
            "name": report.bdi.name,
            "factor": _text(report.bdi.factor),
            "percent": _text(report.bdi.percent),
        },
        "budget_bdis": [{"id": link.pk, "name": link.bdi.name} for link in bdis],
        "origins": [
            _origin(origin, _destination(budget), report.config.route_factor) for origin in report.origins
        ],
        # Cálculo por produto da ANP (vinculado a material do SICRO no orçamento).
        "products": [
            {
                "id": item.product.id,
                "name": item.product.name,
                "unit": item.product.unit,
                "sicro_codes": list(item.sicro_codes),
                "family": item.product.family,
                "modified": item.product.modified,
                "index_name": item.index_name,
                "compared_origins": item.compared,
                "adopted_origin_id": item.adopted.origin.id if item.adopted else None,
                "adopted_price": _text(item.adopted.delivered_price) if item.adopted else None,
                "origins": [_result(result) for result in item.origins],
            }
            for item in report.products
        ],
        # Materiais do SICRO vinculados: preço nas composições, substituição e composições próprias.
        "materials": [
            {
                "code": linked.material.code,
                "description": linked.material.description,
                "unit": linked.material.unit,
                "anp_product_id": linked.product.id,
                "anp_product_name": linked.product.name,
                "adopted_origin_id": linked.result.adopted.origin.id if linked.result.adopted else None,
                **_composition(linked, substitutions.get(linked.material.code)),
                "own_composition": _own_composition(records.get(linked.material.code), used),
            }
            for linked in report.materials
        ],
        "messages": report.messages + _suggestion_messages(budget, report),
        **(extra or {}),
    }
    return Response(data, status=http_status)


def _suggestion_messages(budget, report) -> list[str]:
    with_coordinates = any(origin.latitude is not None for origin in report.origins)
    if with_coordinates and _destination(budget) is None:
        return ["Marque no mapa o ponto do canteiro de obras para sugerir os km até as origens com coordenadas."]
    return []


def _finalized(budget: Budget) -> Response | None:
    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)
    return None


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
    for name in (*INDEX_FIELDS, "pis_percent", "cofins_percent"):
        if name in data:
            setattr(config, name, data[name])
    if "destination" in data:
        config.destination = data["destination"]
    if "destination_uf" in data:
        config.destination_uf = data["destination_uf"]
    if "icms_regime" in data:
        config.icms_regime = data["icms_regime"]
    if "route_factor" in data:
        config.route_factor = data["route_factor"]
    messages = []
    with transaction.atomic():
        config.save()
        if "destination_latitude" in data:
            from app.site import set_site_point

            messages = set_site_point(budget, data["destination_latitude"], data["destination_longitude"]).messages
    return _response(budget, extra={"site_messages": messages} if messages else None)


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
                budget=budget, origin_id=route["origin_id"], defaults={**km, "toll": route["toll"]}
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
