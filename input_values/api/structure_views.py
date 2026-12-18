"""13, passo 2: estruturas de composição do orçamento.

GET    budgets/<id>/composition-structures   as estruturas do orçamento (resumo)
POST   budgets/<id>/composition-structures   {"code", "reference_base_date",
                                              "justification"}: copia a
                                              composição do SICRO para o orçamento
GET    composition-structures/<id>           cabeçalho, itens e o que mudou em
                                              relação ao SICRO
PUT    composition-structures/<id>           {"production", "fic", "justification",
                                              "items": [{"input_group", "code",
                                              "description", "unit", "quantity",
                                              "input_use"}]}: troca os itens
DELETE composition-structures/<id>           a composição volta à do SICRO

A estrutura vale para o orçamento inteiro, nas composições com a mesma
data-base de referência: uma auxiliar alterada muda todas as composições
que a usam, na raiz ou dentro da árvore. Orçamento finalizado não muda (409).
"""

from __future__ import annotations

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.models import Budget
from input_values import structures
from input_values.api.views import FINALIZED_DETAIL, HasInputValueScope
from input_values.models import BudgetCompositionStructure, BudgetCompositionStructureItem
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication


class StructureCreateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    reference_base_date = serializers.DateField()
    justification = serializers.CharField(required=False, allow_blank=True, default="")


class StructureItemSerializer(serializers.Serializer):
    input_group = serializers.ChoiceField(choices=BudgetCompositionStructureItem.GROUPS)
    code = serializers.CharField(max_length=20)
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    unit = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    quantity = serializers.DecimalField(20, 7, min_value=0)
    input_use = serializers.DecimalField(9, 6, min_value=0, max_value=1, required=False, allow_null=True)
    proprietary_item = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["input_group"] != "EQ":
            attrs["input_use"] = None
        elif attrs.get("input_use") is None:
            raise serializers.ValidationError({"input_use": "Equipamento: informe a utilização produtiva (0 a 1)."})
        attrs["code"] = attrs["code"].strip().upper()
        return attrs


class StructureUpdateSerializer(serializers.Serializer):
    production = serializers.DecimalField(20, 7, min_value=0, required=False)
    fic = serializers.DecimalField(20, 7, min_value=0, required=False)
    justification = serializers.CharField(required=False, allow_blank=True)
    items = StructureItemSerializer(many=True, required=False)

    def validate_production(self, value):
        if value <= 0:
            raise serializers.ValidationError("A produção precisa ser maior que zero.")
        return value

    def validate_items(self, value):
        if len(value) > 500:
            raise serializers.ValidationError("No máximo 500 itens.")
        return value


def _summary(structure: BudgetCompositionStructure) -> dict:
    diff = structures.differences(structure)
    return {
        "id": structure.pk,
        "budget_id": structure.budget_id,
        "code": structure.code,
        "reference_base_date": structure.reference_base_date.isoformat(),
        "description": structure.description,
        "unit": structure.unit,
        "production": structures.decimal_text(structure.production),
        "fic": structures.decimal_text(structure.fic),
        "sicro_production": structures.decimal_text(structures._decimal((structure.sicro_data or {}).get("production"), 1)),
        "sicro_fic": structures.decimal_text(structures._decimal((structure.sicro_data or {}).get("fic"), 0)),
        "changed": diff["changed"],
        "changed_items": sum(1 for item in diff["items"] if item["status"] != "UNCHANGED") + len(diff["removed"]),
        "justification": structure.justification,
        "updated_by_user_id": structure.updated_by_user_id,
        "created_at": structure.created_at.isoformat(),
        "updated_at": structure.updated_at.isoformat(),
    }


def _detail(structure: BudgetCompositionStructure) -> dict:
    diff = structures.differences(structure)
    used_by = list(
        structure.budget.compositions.filter(
            composition_id=structure.code, reference_base_date=structure.reference_base_date
        )
        .select_related("service")
        .values_list("service__code", flat=True)
    )
    return {
        **_summary(structure),
        "budget_status": structure.budget.status,
        "used_by_services": sorted(set(used_by)),
        "items": diff["items"],
        "removed": diff["removed"],
    }


def _finalized():
    return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def budget_composition_structures(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "GET":
        user_rows = budget.composition_structures.exclude(source=BudgetCompositionStructure.Source.FINALIZATION)
        copies = budget.composition_structures.filter(source=BudgetCompositionStructure.Source.FINALIZATION)
        return Response(
            {
                "budget_id": budget.pk,
                "budget_status": budget.status,
                "results": [_summary(row) for row in user_rows.prefetch_related("items")],
                # Cópias da finalização (13, passo 3): só a contagem.
                "finalization_copies": copies.count(),
            }
        )
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()

    serializer = StructureCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    code = data["code"].strip()
    base = data["reference_base_date"]
    existing = budget.composition_structures.filter(code=code, reference_base_date=base).first()
    if existing is not None:
        return Response(
            {"detail": f"A composição {code} já tem estrutura neste orçamento.", "id": existing.pk},
            status=status.HTTP_409_CONFLICT,
        )
    if budget.input_substitutions.filter(sicro_code=code).exists():
        return Response(
            {"detail": f"A composição {code} é substituída por uma cotação neste orçamento (Cotações)."},
            status=status.HTTP_409_CONFLICT,
        )
    try:
        sicro = structures.get_composition_source().structure(code, base.isoformat())
    except PricebookError as exc:
        return Response({"detail": f"pricebook-engine indisponível: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
    if sicro is None:
        return Response(
            {"code": [f"Composição {code} não encontrada no SICRO em {base.isoformat()}."]},
            status=status.HTTP_400_BAD_REQUEST,
        )
    with transaction.atomic():
        structure = structures.copy_from_sicro(
            budget, sicro, base, justification=data["justification"], user_id=principal(request).user_id
        )
    return Response(_detail(structure), status=status.HTTP_201_CREATED)


@api_view(["GET", "PUT", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def composition_structure_detail(request, structure_id):
    structure = get_object_or_404(
        BudgetCompositionStructure.objects.select_related("budget").prefetch_related("items"), pk=structure_id
    )
    if request.method == "GET":
        return Response(_detail(structure))
    if structure.budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if request.method == "DELETE":
        structure.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = StructureUpdateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    items = data.get("items")
    if items is not None and any(
        item["input_group"] in ("AX", "TF") and item["code"] == structure.code for item in items
    ):
        return Response(
            {"items": [f"A composição {structure.code} não pode usar a si mesma."]},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if items is not None:
        # UC-19: item próprio só no grupo do tipo dele (composição em AX).
        from own_items.compositions import item_problems
        from own_items.models import OwnItem
        from own_items.domain import project_domain_q

        own = {
            item.code: item
            for item in OwnItem.objects.filter(
                project_domain_q(structure.budget.project), code__in=[row["code"] for row in items]
            )
        }
        problems = item_problems(items, own)
        if problems:
            return Response({"items": problems}, status=status.HTTP_400_BAD_REQUEST)
    with transaction.atomic():
        for name in ("production", "fic", "justification"):
            if name in data:
                setattr(structure, name, data[name])
        structure.updated_by_user_id = principal(request).user_id
        structure.save()
        if items is not None:
            structures.replace_items(structure, items)
    structure = BudgetCompositionStructure.objects.select_related("budget").prefetch_related("items").get(
        pk=structure.pk
    )
    return Response(_detail(structure))
