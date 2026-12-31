"""13, passo 1: valores de insumo do orçamento.

GET    budgets/<id>/input-values                 os valores gravados no orçamento
POST   budgets/<id>/input-values                 {"code", "group": "MA"|"MO"|"EQ",
                                                  "classification": ""|"PR"|"IM",
                                                  "value", "description", "unit",
                                                  "justification"}
POST   budgets/<id>/input-values/from-quotation  {"budget_quotation_id",
                                                  "justification"}: adota a
                                                  cotação da pesquisa de preços
PATCH  input-values/<id>                         {"value", "description", "unit",
                                                  "justification"}
DELETE input-values/<id>                         o insumo volta ao valor do SICRO

O valor gravado substitui o do SICRO em todas as composições do orçamento
(cálculo, detalhe, curva ABC, cronograma, planos). Ele está na unidade do
SICRO e na data-base monetária do orçamento.

Adotar cotação: o valor é o preço da cotação convertido para a unidade do
SICRO (× fator) e reajustado até a data-base do orçamento (mesmo cálculo da
pesquisa de preços); sem série de reajuste, o preço convertido. Recusa (400)
se a unidade cotada não é a do SICRO e a cotação não tem fator, ou se o
reajuste falhou. Adotar de novo o mesmo material troca o valor.

Material informado à mão: descrição, unidade e valor do SICRO vêm do
pricebook-engine (UF e data-base monetária do orçamento). Orçamento
finalizado não muda (409).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.models import Budget
from input_values.models import BudgetInputValue
from quotations.domain.sicro import PricebookError, convert
from security.access import principal
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."
VALUE_PLACES = Decimal("0.0001")


class HasInputValueScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "POST": "budgets:budgets:update",
        "PUT": "budgets:budgets:update",
        "PATCH": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }


def get_sicro_prices():
    """Porta dos preços SICRO (trocada nos testes)."""
    from quotations.api.views import get_sicro_prices as default

    return default()


def _value_field(**kwargs):
    return serializers.DecimalField(20, 4, min_value=0, **kwargs)


class InputValueCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    group = serializers.ChoiceField(choices=BudgetInputValue.Group.choices)
    classification = serializers.ChoiceField(
        choices=BudgetInputValue.Classification.choices, required=False, allow_blank=True, default=""
    )
    value = _value_field()
    description = serializers.CharField(max_length=250, required=False, allow_blank=True, default="")
    unit = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    justification = serializers.CharField(required=False, allow_blank=True, default="")


class InputValueUpdateSerializer(serializers.Serializer):
    value = _value_field(required=False)
    description = serializers.CharField(max_length=250, required=False, allow_blank=True)
    unit = serializers.CharField(max_length=30, required=False, allow_blank=True)
    justification = serializers.CharField(required=False, allow_blank=True)


class FromQuotationSerializer(serializers.Serializer):
    budget_quotation_id = serializers.IntegerField(min_value=1)
    justification = serializers.CharField(required=False, allow_blank=True, default="")


def _brl(value: Decimal) -> str:
    """1234.5 → 1.234,50 (2 casas, ou 4 quando o preço as tem)."""
    places = 2 if value == value.quantize(Decimal("0.01")) else 4
    text = f"{value:,.{places}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def input_value_data(item: BudgetInputValue) -> dict:
    difference = None
    if item.sicro_value:
        difference = ((item.value - item.sicro_value) / item.sicro_value * 100).quantize(Decimal("0.01"))
    return {
        "id": item.pk,
        "budget_id": item.budget_id,
        "code": item.code,
        "group": item.group,
        "classification": item.classification,
        "description": item.description,
        "unit": item.unit,
        "value": str(item.value),
        "sicro_value": None if item.sicro_value is None else str(item.sicro_value),
        "difference_percent": None if difference is None else str(difference),
        "source": item.source,
        "budget_quotation_id": item.budget_quotation_id,
        "justification": item.justification,
        "updated_by_user_id": item.updated_by_user_id,
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
    }


def _list_data(budget: Budget) -> dict:
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        # Cópias da finalização (13, passo 3) não aparecem: só o que o
        # usuário gravou; finalization_copies diz quantas há.
        "results": [
            input_value_data(item)
            for item in budget.input_values.exclude(source=BudgetInputValue.Source.FINALIZATION)
        ],
        "finalization_copies": budget.input_values.filter(source=BudgetInputValue.Source.FINALIZATION).count(),
    }


def _finalized():
    return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)


def _error(field: str, message: str, code=status.HTTP_400_BAD_REQUEST):
    return Response({field: [message]}, status=code)


def _save(item: BudgetInputValue):
    """Valida (clean) e grava; devolve a resposta de erro ou None."""
    try:
        item.full_clean(exclude=["budget", "budget_quotation"], validate_unique=False)
    except DjangoValidationError as exc:
        return Response(exc.message_dict, status=status.HTTP_400_BAD_REQUEST)
    item.save()
    item.refresh_from_db()
    return None


def _sicro_material(budget: Budget, code: str):
    """O material no SICRO da UF e data-base do orçamento: (preço, erro)."""
    try:
        prices = get_sicro_prices().prices(
            [code], uf=budget.source_file_uf.upper(), data_base=budget.monetary_base_date.isoformat()
        )
    except PricebookError as exc:
        return None, str(exc)
    return prices.get(code), None


def _used_in_own_compositions(budget: Budget, code: str):
    """A linha de material com o código numa composição própria do projeto."""
    from own_items.models import OwnCompositionItem
    from own_items.pricing import project_items

    compositions = project_items(budget.project).filter(kind="CO")
    return (
        OwnCompositionItem.objects.filter(composition__in=compositions, code=code, input_group="MA")
        .order_by("-composition_id").first()
    )


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def budget_input_values(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "GET":
        return Response(_list_data(budget))
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()

    serializer = InputValueCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    code = data["code"].strip().upper()
    if budget.input_values.filter(code=code, classification=data["classification"]).exists():
        return Response(
            {"detail": f"O insumo {code} já tem valor neste orçamento: altere-o."},
            status=status.HTTP_409_CONFLICT,
        )
    if budget.input_substitutions.filter(sicro_code=code).exists():
        return Response(
            {"detail": f"O insumo {code} é substituído por uma cotação neste orçamento (Cotações)."},
            status=status.HTTP_409_CONFLICT,
        )

    item = BudgetInputValue(
        budget=budget,
        code=code,
        group=data["group"],
        classification=data["classification"],
        value=data["value"],
        description=data["description"].strip(),
        unit=data["unit"].strip(),
        justification=data["justification"],
        source=BudgetInputValue.Source.MANUAL,
        updated_by_user_id=principal(request).user_id,
    )
    from own_items.pricing import project_items

    own = project_items(budget.project).filter(code=code).first()
    if own is not None:
        # UC-19: item próprio do domínio do projeto; não está no SICRO.
        if own.kind != item.group:
            return _error("group", f"{code} é item próprio do tipo {own.get_kind_display().lower()}.")
        item.description = item.description or own.description
        item.unit = item.unit or own.unit
    elif item.group == BudgetInputValue.Group.MATERIAL:
        price, error = _sicro_material(budget, code)
        if price is None and error is None:
            # Fora do SICRO da UF e data-base (ex.: contêiner do canteiro numa
            # tabela antiga): vale com descrição e unidade, informadas ou as
            # da linha da composição própria do projeto que usa o material.
            used = _used_in_own_compositions(budget, code)
            item.description = item.description or (used.description if used else "")
            item.unit = item.unit or (used.unit if used else "")
            if not item.description or not item.unit:
                return _error(
                    "code",
                    f"Material {code} não encontrado no SICRO de {budget.source_file_uf.upper()} "
                    f"em {budget.monetary_base_date.isoformat()}: informe a descrição e a unidade "
                    "para usar o valor sem o SICRO.",
                )
        if price is not None:
            item.description = item.description or price.description
            item.unit = item.unit or price.unit
            item.sicro_value = price.unit_price
    else:
        # Mão de obra e equipamento da administração local que a tabela antiga
        # do SICRO não tem: sem a unidade, o composition-engine não usa o valor.
        from local_administration.domain.reference import input_reference

        reference = input_reference(code)
        if reference is not None:
            item.description = item.description or reference[0]
            item.unit = item.unit or reference[1]
    error = _save(item)
    if error:
        return error
    return Response(input_value_data(item), status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def input_value_detail(request, input_value_id):
    item = get_object_or_404(BudgetInputValue.objects.select_related("budget"), pk=input_value_id)
    if item.budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if request.method == "DELETE":
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = InputValueUpdateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if "value" in data and data["value"] != item.value:
        # Valor digitado deixa de ser o da cotação.
        item.value = data["value"]
        item.source = BudgetInputValue.Source.MANUAL
        item.budget_quotation = None
    for name in ("description", "unit"):
        if name in data:
            setattr(item, name, data[name].strip())
    if "justification" in data:
        item.justification = data["justification"]
    item.updated_by_user_id = principal(request).user_id
    error = _save(item)
    if error:
        return error
    return Response(input_value_data(item))


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def budget_input_value_from_quotation(request, budget_id):
    from quotations.api.views import _evaluate

    budget = get_object_or_404(Budget, pk=budget_id)
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    serializer = FromQuotationSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    link = budget.quotation_links.filter(pk=data["budget_quotation_id"]).first()
    if link is None:
        return _error("budget_quotation_id", "A cotação não está na pesquisa de preços deste orçamento.")

    evaluations, sicro_error, adjustment_error = _evaluate(
        [link],
        uf=budget.source_file_uf.upper(),
        target=budget.monetary_base_date,
        code_of=lambda item: item.material_code_snapshot,
        price_of=lambda item: item.unit_price_snapshot,
        unit_of=lambda item: item.unit_snapshot,
        quoted_of=lambda item: item.quoted_at_snapshot,
        index_of=lambda item: item.adjustment_index_id_snapshot,
        factor_of=lambda item: item.unit_conversion_factor_snapshot,
    )
    if sicro_error or adjustment_error:
        return Response(
            {"detail": f"pricebook-engine indisponível: {sicro_error or adjustment_error}"},
            status=status.HTTP_502_BAD_GATEWAY,
        )
    adjustment, comparison = evaluations.get(link.pk, (None, None))
    code = link.material_code_snapshot
    if comparison is None:
        return _error(
            "budget_quotation_id",
            f"Material {code} não encontrado no SICRO de {budget.source_file_uf.upper()} "
            f"em {budget.monetary_base_date.isoformat()}.",
        )
    if not comparison.comparable:
        return _error(
            "budget_quotation_id",
            f"A cotação está em {link.unit_snapshot} e o SICRO em {comparison.price.unit}: "
            "informe o fator de conversão na cotação antes de adotá-la.",
        )
    if link.adjustment_index_id_snapshot:
        if adjustment is None or adjustment.adjusted_unit_price is None:
            reason = adjustment.error if adjustment and adjustment.error else "série de reajuste indisponível"
            return _error("budget_quotation_id", f"Não foi possível reajustar a cotação: {reason}.")
        value = adjustment.adjusted_unit_price
    else:
        value = convert(link.unit_price_snapshot, link.unit_conversion_factor_snapshot)
    value = value.quantize(VALUE_PLACES, rounding=ROUND_HALF_UP)

    if budget.input_substitutions.filter(sicro_code=code).exists():
        return Response(
            {"detail": f"O material {code} é substituído por uma cotação neste orçamento (Cotações)."},
            status=status.HTTP_409_CONFLICT,
        )
    item = budget.input_values.filter(code=code, classification="").first()
    created = item is None
    if created:
        item = BudgetInputValue(budget=budget, code=code, group=BudgetInputValue.Group.MATERIAL)
    item.group = BudgetInputValue.Group.MATERIAL
    item.description = comparison.price.description
    item.unit = comparison.price.unit
    item.value = value
    item.sicro_value = comparison.price.unit_price
    item.source = BudgetInputValue.Source.QUOTATION
    item.budget_quotation = link
    item.justification = data["justification"] or (
        f"Cotação {link.supplier_name_snapshot} de {link.quoted_at_snapshot:%d/%m/%Y}: "
        f"R$ {_brl(link.unit_price_snapshot)}/{link.unit_snapshot}."
    )
    item.updated_by_user_id = principal(request).user_id
    error = _save(item)
    if error:
        return error
    return Response(
        input_value_data(item), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK
    )
