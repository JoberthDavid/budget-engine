"""Cotações: insumos novos que substituem itens do SICRO no orçamento.

GET    budgets/<id>/input-substitutions        lista (?group=EQ|MA|MO|AX)
POST   budgets/<id>/input-substitutions        cria; source=ASPHALT: material
                                               asfáltico com o preço calculado
                                               (ANP + ICMS) a cada cálculo
PATCH  input-substitutions/<id>                altera o insumo novo e os valores
DELETE input-substitutions/<id>                volta ao item do SICRO

O item do SICRO não pode ter, ao mesmo tempo, valor em Valores de insumo
(equipamento, material, mão de obra) ou estrutura própria no orçamento
(atividade auxiliar): a cotação é a única troca dele.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.models import Budget
from input_values import structures
from input_values.api.views import HasInputValueScope, _finalized, _sicro_material
from input_values.models import BudgetCompositionStructure, BudgetInputSubstitution, BudgetInputValue
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication

Group = BudgetInputSubstitution.Group
Source = BudgetInputSubstitution.Source
VALUE_FIELDS = ("value", "productive_value", "unproductive_value")
CODE_PREFIX = {"EQ": "CT-EQ", "MA": "CT-MA", "MO": "CT-MO", "AX": "CT-AX"}


def _value(**kwargs):
    return serializers.DecimalField(20, 4, min_value=0, required=False, allow_null=True, **kwargs)


class SubstitutionSerializer(serializers.Serializer):
    code = serializers.RegexField(r"^[A-Za-z0-9._-]{1,20}$", required=False, allow_blank=True)
    description = serializers.CharField(max_length=250, required=False)
    value = _value()
    productive_value = _value()
    unproductive_value = _value()
    supplier = serializers.CharField(max_length=200, required=False, allow_blank=True)
    quoted_at = serializers.DateField(required=False, allow_null=True)
    source_document = serializers.CharField(max_length=500, required=False, allow_blank=True)
    justification = serializers.CharField(required=False, allow_blank=True)


class SubstitutionCreateSerializer(SubstitutionSerializer):
    group = serializers.ChoiceField(choices=Group.choices)
    source = serializers.ChoiceField(choices=Source.choices, default=Source.QUOTATION)
    sicro_code = serializers.CharField(max_length=20)
    sicro_description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    sicro_unit = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    # Material asfáltico: vazio, vem da descrição do SICRO.
    description = serializers.CharField(max_length=250, required=False, allow_blank=True, default="")


def _text(value) -> str | None:
    return None if value is None else str(value)


def substitution_data(row: BudgetInputSubstitution) -> dict:
    return {
        "id": row.pk,
        "budget_id": row.budget_id,
        "group": row.group,
        "source": row.source,
        "sicro_code": row.sicro_code,
        "sicro_description": row.sicro_description,
        "sicro_unit": row.sicro_unit,
        "code": row.code,
        "description": row.description,
        "value": _text(row.value),
        "productive_value": _text(row.productive_value),
        "unproductive_value": _text(row.unproductive_value),
        "supplier": row.supplier,
        "quoted_at": row.quoted_at.isoformat() if row.quoted_at else None,
        "source_document": row.source_document,
        "justification": row.justification,
        "updated_by_user_id": row.updated_by_user_id,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _error(field: str, message: str, code=status.HTTP_400_BAD_REQUEST):
    return Response({field: [message]}, status=code)


def _next_code(budget: Budget, group: str) -> str:
    prefix = CODE_PREFIX[group]
    used = set(budget.input_substitutions.values_list("code", flat=True))
    number = 1
    while f"{prefix}-{number:03d}" in used:
        number += 1
    return f"{prefix}-{number:03d}"


def _sicro_composition(budget: Budget, code: str):
    """A auxiliar no SICRO, na data-base mais recente das composições do
    orçamento: (estrutura, erro)."""
    bases = sorted(set(budget.compositions.values_list("reference_base_date", flat=True)), reverse=True)
    if not bases:
        return None, None
    try:
        source = structures.get_composition_source()
        for base in bases:
            found = source.structure(code, base.isoformat())
            if found:
                return found, None
    except PricebookError as exc:
        return None, str(exc)
    return None, None


def _asphalt_material(code: str):
    """O material asfáltico (código SICRO) no pricebook-engine: (material, erro)."""
    from asphalt.application import get_asphalt_prices

    try:
        materials = get_asphalt_prices().materials()
    except PricebookError as exc:
        return None, str(exc)
    return next((item for item in materials if item.code == code), None), None


def _conflict(budget: Budget, group: str, code: str):
    if group == Group.AUXILIARY:
        if budget.composition_structures.filter(code=code, source=BudgetCompositionStructure.Source.USER).exists():
            return Response(
                {"detail": f"{code} tem estrutura própria neste orçamento: volte-a ao SICRO antes de cotá-la."},
                status=status.HTTP_409_CONFLICT,
            )
    elif budget.input_values.filter(code=code).exclude(source=BudgetInputValue.Source.FINALIZATION).exists():
        return Response(
            {"detail": f"{code} tem valor em Valores de insumo: apague-o antes de substituí-lo por uma cotação."},
            status=status.HTTP_409_CONFLICT,
        )
    return None


def _save(row: BudgetInputSubstitution):
    try:
        row.full_clean(exclude=["budget"], validate_unique=False)
    except DjangoValidationError as exc:
        return Response(exc.message_dict, status=status.HTTP_400_BAD_REQUEST)
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError:
        return _error("code", f"O código {row.code} já é usado por outra cotação deste orçamento.")
    return None


def _apply(row: BudgetInputSubstitution, data: dict) -> None:
    for name in (
        "description", "value", "productive_value", "unproductive_value",
        "supplier", "quoted_at", "source_document", "justification",
    ):
        # Material asfáltico: o preço é sempre o calculado.
        if row.source == Source.ASPHALT and name in VALUE_FIELDS:
            continue
        if name == "description" and not (data.get(name) or "").strip():
            continue
        if name in data:
            value = data[name]
            setattr(row, name, value.strip() if isinstance(value, str) and name != "justification" else value)
    if data.get("code"):
        row.code = data["code"].strip().upper()


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def budget_input_substitutions(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "GET":
        rows = budget.input_substitutions.all()
        group = request.query_params.get("group")
        if group:
            rows = rows.filter(group=group)
        return Response(
            {
                "budget_id": budget.pk,
                "budget_status": budget.status,
                "results": [substitution_data(row) for row in rows],
            }
        )
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()

    serializer = SubstitutionCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    group = data["group"]
    sicro_code = data["sicro_code"].strip().upper()
    if budget.input_substitutions.filter(sicro_code=sicro_code).exists():
        return Response(
            {"detail": f"{sicro_code} já é substituído por uma cotação neste orçamento: altere-a."},
            status=status.HTTP_409_CONFLICT,
        )
    conflict = _conflict(budget, group, sicro_code)
    if conflict:
        return conflict

    source = data["source"]
    if source == Source.ASPHALT and group != Group.MATERIAL:
        return _error("group", "Material asfáltico substitui só material (MA).")
    if source == Source.QUOTATION and not data["description"].strip():
        return _error("description", "Informe a descrição do insumo novo.")

    row = BudgetInputSubstitution(
        budget=budget,
        group=group,
        source=source,
        sicro_code=sicro_code,
        sicro_description=data["sicro_description"].strip(),
        sicro_unit=data["sicro_unit"].strip(),
        updated_by_user_id=principal(request).user_id,
    )
    if source == Source.ASPHALT:
        material, error = _asphalt_material(sicro_code)
        if error:
            return Response({"detail": f"pricebook-engine indisponível: {error}"}, status=status.HTTP_502_BAD_GATEWAY)
        if material is None:
            return _error("sicro_code", f"{sicro_code} não é material asfáltico do pricebook-engine.")
        row.sicro_description = row.sicro_description or material.description
        row.sicro_unit = row.sicro_unit or material.unit
        row.description = f"{material.description} (ANP + ICMS)"[:250]
    elif group == Group.MATERIAL:
        price, error = _sicro_material(budget, sicro_code)
        if price is None and error is None:
            return _error(
                "sicro_code",
                f"Material {sicro_code} não encontrado no SICRO de {budget.source_file_uf.upper()} "
                f"em {budget.monetary_base_date.isoformat()}.",
            )
        if price is not None:
            row.sicro_description = row.sicro_description or price.description
            row.sicro_unit = row.sicro_unit or price.unit
    elif group == Group.AUXILIARY:
        found, error = _sicro_composition(budget, sicro_code)
        if error:
            return Response({"detail": f"pricebook-engine indisponível: {error}"}, status=status.HTTP_502_BAD_GATEWAY)
        if found is None:
            return _error("sicro_code", f"Composição {sicro_code} não encontrada no SICRO nas data-bases do orçamento.")
        row.sicro_description = row.sicro_description or str(found.get("generic_description") or "")
        row.sicro_unit = row.sicro_unit or str(found.get("unit") or "")
    _apply(row, data)
    if not row.code:
        row.code = _next_code(budget, group)
    error = _save(row)
    if error:
        return error
    row.refresh_from_db()
    return Response(substitution_data(row), status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def input_substitution_detail(request, substitution_id):
    row = get_object_or_404(BudgetInputSubstitution.objects.select_related("budget"), pk=substitution_id)
    if row.budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if request.method == "DELETE":
        row.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    serializer = SubstitutionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    _apply(row, serializer.validated_data)
    row.updated_by_user_id = principal(request).user_id
    error = _save(row)
    if error:
        return error
    row.refresh_from_db()
    return Response(substitution_data(row))
