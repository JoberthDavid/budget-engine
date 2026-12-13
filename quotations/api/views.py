"""UC-08: cotação de materiais e comparação com o SICRO.

Cotações do fornecedor:

    GET    quotations             lista; com compare_uf e compare_data_base,
                                  cada cotação traz o reajuste até a data-base,
                                  o preço SICRO e a diferença
    POST   quotations             cadastra
    GET    quotations/<id>
    PATCH  quotations/<id>        altera; "status" CANCELLED ou EXPIRED invalida
    DELETE quotations/<id>

Pesquisa de preços do orçamento (cotações usadas, com snapshot):

    GET    budgets/<id>/quotations             com a comparação na UF e na
                                               data-base monetária do orçamento
                                               e o frete até a obra
    POST   budgets/<id>/quotations             {"quotation_id", "notes"}
    PATCH  budgets/<id>/quotations/<link_id>   frete: {"destination",
                                               "km": {"LN", "RP", "PV", "FO"}}
    DELETE budgets/<id>/quotations/<link_id>

Frete até a obra (UC-8b, quotations/domain/delivery.py): km por tipo de
via × custo da composição de transporte do SICRO para o material (R$/t·km)
× massa por unidade do SICRO. Sem km na cotação, vale a rota do material
nos transportes do orçamento. Preço posto na obra = preço reajustado na
unidade do SICRO + frete por unidade.

O material é o código SICRO: a descrição e a unidade vêm do pricebook-engine
(data-base mais recente), e a tabela de materiais local guarda uma cópia.
Cadastrar a cotação registra que o local oferta o material.

Reajuste: cada cotação tem uma série dos índices de reajustamento do DNIT
(pricebook-engine; IGP-DI quando não informada). O preço cotado vai para a
data-base por I(mês da data-base) / I(mês da cotação), e é esse preço
reajustado que se compara com o SICRO.

Conversão de unidades: a unidade base é a do sistema de referência
(SICRO). O fator da cotação diz quantas unidades cotadas há numa unidade
do SICRO; o preço comparado é preço × fator × reajuste. Sem fator, vale 1. O reajuste é calculado a cada
consulta, também na pesquisa do orçamento: o índice de uma data-base
futura ainda pode não ter sido publicado.

Cotação usada em orçamento só muda as observações e não pode ser excluída
(409). Orçamento finalizado não muda a pesquisa (409).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response

from app.models import Budget
from occurrences.models import Material, SupplierLocation, SupplierLocationMaterial
from quotations.adapters.pricebook_prices import (
    PricebookAdjustmentIndexAdapter,
    PricebookMaterialPriceAdapter,
)
from quotations.api.permissions import (
    HasBudgetQuotationScope,
    HasQuotationListScope,
    HasQuotationObjectScope,
)
from quotations.domain.adjustment import (
    IndexSeries,
    adjust,
    default_series,
    months_needed,
)
from quotations.delivery_service import budget_deliveries
from quotations.domain.delivery import VIAS, Delivery
from quotations.domain.sicro import PRICE, PricebookError, compare, convert
from quotations.models import BudgetQuotation, SupplierQuotation
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."
IN_USE_DETAIL = "A cotação é usada em orçamento: só as observações podem mudar."


def get_sicro_prices():
    """Porta dos preços SICRO (trocada nos testes)."""
    return PricebookMaterialPriceAdapter()


def get_adjustment_indexes():
    """Porta dos índices de reajustamento (trocada nos testes)."""
    return PricebookAdjustmentIndexAdapter()


def _text(value):
    return None if value is None else str(value)


def _date(value):
    return None if value is None else value.isoformat()


# ----------------------------------------------------------------------
# Serializers
# ----------------------------------------------------------------------


class QuotationCreateSerializer(serializers.Serializer):
    supplier_location_id = serializers.IntegerField(min_value=1)
    material_code = serializers.CharField(max_length=50)
    quoted_at = serializers.DateField()
    valid_until = serializers.DateField(required=False, allow_null=True)
    unit_price = serializers.DecimalField(max_digits=18, decimal_places=6, min_value=0)
    # Sem unidade, vale a unidade SICRO do material.
    unit = serializers.CharField(max_length=30, required=False, allow_blank=True)
    status = serializers.ChoiceField(
        choices=[SupplierQuotation.Status.DRAFT, SupplierQuotation.Status.VALID],
        default=SupplierQuotation.Status.VALID,
    )
    source_document = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    # Série do reajuste; sem ela, IGP-DI.
    adjustment_index_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    # Unidades cotadas por unidade do SICRO; sem ele, 1.
    unit_conversion_factor = serializers.DecimalField(
        max_digits=18, decimal_places=6, min_value=Decimal("0.000001"), required=False, allow_null=True
    )


class QuotationUpdateSerializer(serializers.Serializer):
    quoted_at = serializers.DateField(required=False)
    valid_until = serializers.DateField(required=False, allow_null=True)
    unit_price = serializers.DecimalField(max_digits=18, decimal_places=6, min_value=0, required=False)
    unit = serializers.CharField(max_length=30, required=False)
    status = serializers.ChoiceField(choices=SupplierQuotation.Status.choices, required=False)
    source_document = serializers.CharField(max_length=500, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    adjustment_index_id = serializers.IntegerField(min_value=1, required=False)
    unit_conversion_factor = serializers.DecimalField(
        max_digits=18, decimal_places=6, min_value=Decimal("0.000001"), required=False, allow_null=True
    )


class BudgetQuotationFreightSerializer(serializers.Serializer):
    destination = serializers.CharField(max_length=200, allow_blank=True, required=False)
    km = serializers.DictField(
        child=serializers.DecimalField(max_digits=12, decimal_places=3, min_value=Decimal("0")),
        required=False,
    )

    def validate_km(self, value):
        unknown = sorted(set(value) - set(VIAS))
        if unknown:
            raise serializers.ValidationError(
                f"Tipos de via desconhecidos: {', '.join(unknown)} (use {', '.join(VIAS)})."
            )
        return value


class BudgetQuotationCreateSerializer(serializers.Serializer):
    quotation_id = serializers.IntegerField(min_value=1)
    notes = serializers.CharField(required=False, allow_blank=True, default="")


def _validation_response(exc: DjangoValidationError) -> Response:
    detail = exc.message_dict if hasattr(exc, "error_dict") else {"detail": exc.messages}
    return Response(detail, status=status.HTTP_400_BAD_REQUEST)


# ----------------------------------------------------------------------
# Representação
# ----------------------------------------------------------------------


def _comparison_data(comparison):
    if comparison is None:
        return None
    price = comparison.price
    return {
        "uf": price.uf,
        "data_base": price.data_base,
        "unit": price.unit,
        "unit_price": _text(price.unit_price),
        "comparable": comparison.comparable,
        "difference": _text(comparison.difference),
        "difference_percent": _text(comparison.difference_percent),
    }


def _adjustment_data(adjustment):
    if adjustment is None:
        return None
    return {
        "index_id": adjustment.index_id,
        "index_name": adjustment.index_name,
        "quotation_month": _date(adjustment.quotation_month),
        "target_month": _date(adjustment.target_month),
        "quotation_index": _text(adjustment.quotation_index),
        "target_index": _text(adjustment.target_index),
        "factor": _text(adjustment.factor),
        "adjusted_unit_price": _text(adjustment.adjusted_unit_price),
        "error": adjustment.error,
    }


def _conversion_data(unit_price, unit, factor, base_unit):
    """Conversão para a unidade base (a do SICRO); None sem fator."""
    if factor is None:
        return None
    return {
        "factor": _text(factor),
        "from_unit": unit,
        "to_unit": base_unit,
        "converted_unit_price": _text(convert(unit_price, factor).quantize(PRICE)),
    }


def _index_data(index_id, name):
    return {"id": index_id, "name": name} if index_id else None


def quotation_data(
    quotation: SupplierQuotation,
    evaluation=(None, None),
    *,
    in_use: bool | None = None,
) -> dict:
    adjustment, comparison = evaluation
    location = quotation.supplier_location
    supplier = location.supplier
    today = date.today()

    return {
        "id": quotation.pk,
        "material": {
            "id": quotation.material_id,
            "code": quotation.material.code,
            "description": quotation.material.description,
            "unit": quotation.material.unit,
        },
        "supplier": {
            "id": supplier.pk,
            "name": supplier.trade_name or supplier.legal_name,
            "cnpj": supplier.cnpj or "",
        },
        "supplier_location": {
            "id": location.pk,
            "name": location.name,
            "municipality": location.municipality,
            "state": location.state,
        },
        "quoted_at": _date(quotation.quoted_at),
        "valid_until": _date(quotation.valid_until),
        "is_expired": bool(quotation.valid_until and quotation.valid_until < today),
        "unit_price": _text(quotation.unit_price),
        "unit": quotation.unit,
        "status": quotation.status,
        "source_document": quotation.source_document,
        "notes": quotation.notes,
        "in_use": (
            in_use if in_use is not None else quotation.budget_links.exists()
        ),
        "adjustment_index": _index_data(quotation.adjustment_index_id, quotation.adjustment_index_name),
        "unit_conversion": _conversion_data(
            quotation.unit_price, quotation.unit, quotation.unit_conversion_factor, quotation.material.unit
        ),
        "adjustment": _adjustment_data(adjustment),
        "sicro": _comparison_data(comparison),
    }


def _km_data(km) -> dict:
    return {via: _text(km[via] if km.get(via) is not None else Decimal("0.000")) for via in VIAS}


def _transport_data(link: BudgetQuotation, item: Delivery | None) -> dict:
    if item is None:
        return {"destination": link.destination, "km": _km_data(link.km()), "source": None}
    suggestion = item.suggestion
    return {
        "destination": link.destination,
        "km": _km_data(link.km()),
        "source": item.source,
        "applied": {"destination": item.destination, "km": _km_data(item.km)},
        "suggestion": (
            {
                "origin": suggestion.origin,
                "destination": suggestion.destination,
                "km": _km_data(suggestion.km),
                "services": suggestion.services,
            }
            if suggestion
            else None
        ),
        "mass_per_unit": _text(item.mass_per_unit),
        "mass_data_base": item.mass_data_base,
        "mass_substituted": item.mass_substituted,
        "lines": [
            {
                "via": line.via,
                "km": _text(line.km),
                "transport_code": line.transport_code,
                "transport_description": line.transport_description,
                "unit_cost": _text(line.unit_cost),
                "cost_per_ton": _text(line.cost_per_ton),
            }
            for line in item.lines
        ],
        "cost_per_ton": _text(item.cost_per_ton),
        "cost_per_unit": _text(item.cost_per_unit),
        "delivered_unit_price": _text(item.delivered_unit_price),
        "error": item.error,
    }


def link_data(link: BudgetQuotation, evaluation=(None, None), delivery: Delivery | None = None) -> dict:
    adjustment, comparison = evaluation
    return {
        "id": link.pk,
        "quotation_id": link.quotation_id,
        "material_code": link.material_code_snapshot,
        "material_description": link.material_description_snapshot,
        "supplier_name": link.supplier_name_snapshot,
        "supplier_cnpj": link.supplier_cnpj_snapshot,
        "location_name": link.location_name_snapshot,
        "municipality": link.municipality_snapshot,
        "state": link.state_snapshot,
        "quoted_at": _date(link.quoted_at_snapshot),
        "valid_until": _date(link.valid_until_snapshot),
        "unit_price": _text(link.unit_price_snapshot),
        "unit": link.unit_snapshot,
        "source_document": link.source_document_snapshot,
        "notes": link.notes,
        "associated_at": link.associated_at.isoformat(),
        "adjustment_index": _index_data(link.adjustment_index_id_snapshot, link.adjustment_index_name_snapshot),
        "unit_conversion": _conversion_data(
            link.unit_price_snapshot,
            link.unit_snapshot,
            link.unit_conversion_factor_snapshot,
            link.quotation.material.unit,
        ),
        "adjustment": _adjustment_data(adjustment),
        "sicro": _comparison_data(comparison),
        "transport": _transport_data(link, delivery),
    }


def _evaluate(items, *, uf: str, target: date, code_of, price_of, unit_of, quoted_of, index_of, factor_of):
    """Conversão, reajuste até a data-base e comparação com o SICRO de cada item.

    O reajuste parte do preço já na unidade do SICRO (preço × fator).

    Uma consulta de preços SICRO para a lista, uma de séries e uma de
    valores por série usada. Falha do pricebook vira mensagem, e a lista
    sai sem o que faltou.
    """
    if not items:
        return {}, None, None

    adjustments, adjustment_error = {}, None
    try:
        index_port = get_adjustment_indexes()
        series = {item.id: item for item in index_port.series()} if any(index_of(i) for i in items) else {}
        by_index: dict[int, list] = {}
        for item in items:
            if index_of(item):
                by_index.setdefault(index_of(item), []).append(item)
        for index_id, members in by_index.items():
            item_series = series.get(index_id)
            if item_series is None:
                continue
            months = sorted({m for member in members for m in months_needed(quoted_of(member), target)})
            values = index_port.values(index_id, months)
            for member in members:
                adjustments[member.pk] = adjust(
                    convert(price_of(member), factor_of(member)),
                    quoted_of(member),
                    target,
                    item_series,
                    values,
                )
    except PricebookError as exc:
        adjustments, adjustment_error = {}, str(exc)

    comparisons, sicro_error = {}, None
    try:
        prices = get_sicro_prices().prices(
            [code_of(item) for item in items], uf=uf, data_base=target.isoformat()
        )
    except PricebookError as exc:
        prices, sicro_error = {}, str(exc)

    for item in items:
        price = prices.get(code_of(item))
        if price is not None:
            adjustment = adjustments.get(item.pk)
            adjusted = adjustment.adjusted_unit_price if adjustment else None
            comparisons[item.pk] = compare(
                adjusted, unit_of(item), price, converted=factor_of(item) is not None
            )

    evaluations = {
        item.pk: (adjustments.get(item.pk), comparisons.get(item.pk))
        for item in items
    }
    return evaluations, sicro_error, adjustment_error


def _series_for(index_id: int | None) -> IndexSeries:
    """A série pedida, ou a padrão (IGP-DI). Erros: ValueError e PricebookError."""
    series = get_adjustment_indexes().series()
    if index_id is None:
        chosen = default_series(series)
        if chosen is None:
            raise ValueError("A série padrão de reajuste (IGP-DI) não está cadastrada no pricebook-engine.")
        return chosen
    chosen = next((item for item in series if item.id == index_id), None)
    if chosen is None:
        raise ValueError(f"Série de índice {index_id} não encontrada no pricebook-engine.")
    return chosen


# ----------------------------------------------------------------------
# Cotações do fornecedor
# ----------------------------------------------------------------------


def _quotations_queryset():
    return SupplierQuotation.objects.select_related(
        "material", "supplier_location__supplier"
    )


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasQuotationListScope])
def quotations(request):
    if request.method == "POST":
        return _create_quotation(request)

    params = request.query_params
    queryset = _quotations_queryset().order_by("material__code", "-quoted_at", "-id")

    if params.get("material_code"):
        queryset = queryset.filter(material__code=params["material_code"])
    if params.get("supplier_location_id"):
        queryset = queryset.filter(supplier_location_id=params["supplier_location_id"])
    if params.get("supplier_id"):
        queryset = queryset.filter(supplier_location__supplier_id=params["supplier_id"])
    if params.get("status"):
        queryset = queryset.filter(status=params["status"].upper())
    if params.get("search"):
        term = params["search"].strip()
        queryset = queryset.filter(
            Q(material__code__icontains=term)
            | Q(material__description__icontains=term)
            | Q(supplier_location__supplier__legal_name__icontains=term)
            | Q(supplier_location__supplier__trade_name__icontains=term)
            | Q(supplier_location__name__icontains=term)
        )

    items = list(queryset[:500])
    in_use = set(
        BudgetQuotation.objects.filter(quotation__in=items).values_list("quotation_id", flat=True)
    )

    uf = (params.get("compare_uf") or "").strip().upper()
    data_base = (params.get("compare_data_base") or "").strip()
    evaluations, sicro_error, adjustment_error = {}, None, None
    if uf and data_base:
        try:
            target = date.fromisoformat(data_base)
        except ValueError:
            return Response(
                {"detail": "compare_data_base precisa ser uma data (AAAA-MM-DD)."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        evaluations, sicro_error, adjustment_error = _evaluate(
            items,
            uf=uf,
            target=target,
            code_of=lambda item: item.material.code,
            price_of=lambda item: item.unit_price,
            unit_of=lambda item: item.unit,
            quoted_of=lambda item: item.quoted_at,
            index_of=lambda item: item.adjustment_index_id,
            factor_of=lambda item: item.unit_conversion_factor,
        )

    return Response(
        {
            "compare": {"uf": uf, "data_base": data_base} if uf and data_base else None,
            "sicro_error": sicro_error,
            "adjustment_error": adjustment_error,
            "results": [
                quotation_data(item, evaluations.get(item.pk, (None, None)), in_use=item.pk in in_use)
                for item in items
            ],
        }
    )


def _create_quotation(request):
    serializer = QuotationCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    location = SupplierLocation.objects.filter(pk=data["supplier_location_id"]).first()
    if location is None:
        return Response(
            {"supplier_location_id": ["Local de fornecimento não encontrado."]},
            status=status.HTTP_400_BAD_REQUEST,
        )

    code = data["material_code"].strip().upper()
    try:
        sicro = get_sicro_prices().latest(code)
        series = _series_for(data.get("adjustment_index_id"))
    except ValueError as exc:
        return Response({"adjustment_index_id": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
    except PricebookError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
    if sicro is None:
        return Response(
            {"material_code": [f"Material {code} não encontrado no SICRO."]},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        with transaction.atomic():
            material, _ = Material.objects.update_or_create(
                code=code,
                defaults={
                    "description": sicro.description or code,
                    "unit": sicro.unit,
                    "active": True,
                },
            )
            # A cotação registra que o local oferta o material.
            SupplierLocationMaterial.objects.update_or_create(
                supplier_location=location,
                material=material,
                defaults={"active": True},
            )
            quotation = SupplierQuotation(
                supplier_location=location,
                material=material,
                quoted_at=data["quoted_at"],
                valid_until=data.get("valid_until"),
                unit_price=data["unit_price"],
                unit=(data.get("unit") or sicro.unit).strip(),
                status=data["status"],
                source_document=data["source_document"],
                notes=data["notes"],
                adjustment_index_id=series.id,
                adjustment_index_name=series.label,
                unit_conversion_factor=data.get("unit_conversion_factor"),
            )
            quotation.save()
    except DjangoValidationError as exc:
        return _validation_response(exc)

    quotation = _quotations_queryset().get(pk=quotation.pk)
    return Response(quotation_data(quotation, in_use=False), status=status.HTTP_201_CREATED)


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasQuotationObjectScope])
def quotation_detail(request, quotation_id):
    quotation = get_object_or_404(_quotations_queryset(), pk=quotation_id)
    in_use = quotation.budget_links.exists()

    if request.method == "GET":
        return Response(quotation_data(quotation, in_use=in_use))

    if request.method == "DELETE":
        if in_use:
            return Response(
                {"detail": "A cotação é usada em orçamento e não pode ser excluída."},
                status=status.HTTP_409_CONFLICT,
            )
        quotation.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = QuotationUpdateSerializer(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    changes = serializer.validated_data

    if in_use and set(changes) - {"notes"}:
        return Response({"detail": IN_USE_DETAIL}, status=status.HTTP_409_CONFLICT)

    if "adjustment_index_id" in changes:
        try:
            series = _series_for(changes.pop("adjustment_index_id"))
        except ValueError as exc:
            return Response({"adjustment_index_id": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        except PricebookError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        quotation.adjustment_index_id = series.id
        quotation.adjustment_index_name = series.label

    for field, value in changes.items():
        setattr(quotation, field, value)

    try:
        quotation.save()
    except DjangoValidationError as exc:
        return _validation_response(exc)

    return Response(quotation_data(quotation, in_use=in_use))


# ----------------------------------------------------------------------
# Pesquisa de preços do orçamento
# ----------------------------------------------------------------------


def _budget_links_response(budget: Budget) -> Response:
    links = list(budget.quotation_links.select_related("quotation__material").order_by("material_code_snapshot", "unit_price_snapshot", "id"))
    evaluations, sicro_error, adjustment_error = _evaluate(
        links,
        uf=budget.source_file_uf.upper(),
        target=budget.monetary_base_date,
        code_of=lambda link: link.material_code_snapshot,
        price_of=lambda link: link.unit_price_snapshot,
        unit_of=lambda link: link.unit_snapshot,
        quoted_of=lambda link: link.quoted_at_snapshot,
        index_of=lambda link: link.adjustment_index_id_snapshot,
        factor_of=lambda link: link.unit_conversion_factor_snapshot,
    )
    deliveries, transport_error = budget_deliveries(budget, links, evaluations)
    return Response(
        {
            "budget_id": budget.pk,
            "budget_status": budget.status,
            "compare": {
                "uf": budget.source_file_uf.upper(),
                "data_base": budget.monetary_base_date.isoformat(),
            },
            "sicro_error": sicro_error,
            "adjustment_error": adjustment_error,
            "transport_error": transport_error,
            "results": [
                link_data(link, evaluations.get(link.pk, (None, None)), deliveries.get(link.pk))
                for link in links
            ],
        }
    )


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetQuotationScope])
def budget_quotations(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)

    if request.method == "GET":
        return _budget_links_response(budget)

    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)

    serializer = BudgetQuotationCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    quotation = SupplierQuotation.objects.filter(pk=data["quotation_id"]).first()
    if quotation is None:
        return Response(
            {"quotation_id": ["Cotação não encontrada."]},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if BudgetQuotation.objects.filter(budget=budget, quotation=quotation).exists():
        return Response(
            {"detail": "A cotação já está na pesquisa de preços deste orçamento."},
            status=status.HTTP_409_CONFLICT,
        )

    try:
        link = BudgetQuotation(budget=budget, quotation=quotation, notes=data["notes"])
        link.save()
    except DjangoValidationError as exc:
        return _validation_response(exc)

    return Response(link_data(link), status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetQuotationScope])
def budget_quotation_detail(request, budget_id, link_id):
    link = get_object_or_404(BudgetQuotation.objects.select_related("budget"), pk=link_id, budget_id=budget_id)

    if link.budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)

    if request.method == "DELETE":
        link.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    # PATCH: frete até a obra. km ausente mantém o valor; via ausente em
    # "km" vira 0 (o corpo traz a rota inteira).
    serializer = BudgetQuotationFreightSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if "destination" in data:
        link.destination = data["destination"].strip()
    if "km" in data:
        for via in VIAS:
            setattr(link, f"km_{via.lower()}", data["km"].get(via, Decimal("0")))
    try:
        link.save()
    except DjangoValidationError as exc:
        return _validation_response(exc)
    return _budget_links_response(link.budget)
