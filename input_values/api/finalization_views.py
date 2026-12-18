"""13, passo 3: finalização do orçamento.

GET    budgets/<id>/finalization       resumo da finalização (null se não finalizado)
POST   budgets/<id>/finalization       finaliza: copia do SICRO os valores e as
                                       estruturas usados e guarda o resultado
DELETE budgets/<id>/finalization       reabre: apaga as cópias e o resultado
                                       guardado; o orçamento volta a ativo
GET    budgets/<id>/calculation-data   valores de insumo e estruturas do orçamento
                                       no formato do composition-engine, para o
                                       detalhe de uma composição do orçamento
"""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.models import Budget
from input_values import finalization
from input_values.api.views import HasInputValueScope
from input_values.structures import engine_payload
from security.access import principal
from security.authentication import ManifoldJWTAuthentication


def _data(budget: Budget) -> dict:
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "finalization": finalization.summary(finalization.stored(budget)),
    }


@api_view(["GET", "POST", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def budget_finalization(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "GET":
        return Response(_data(budget))
    try:
        if request.method == "POST":
            finalization.finalize(budget, principal(request).user_id)
            budget.refresh_from_db()
            return Response(_data(budget), status=status.HTTP_201_CREATED)
        finalization.reopen(budget)
    except finalization.FinalizationError as exc:
        return Response({"detail": str(exc), "issues": exc.issues}, status=exc.status)
    budget.refresh_from_db()
    return Response(_data(budget))


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def budget_calculation_data(request, budget_id):
    from own_items.compositions import budget_compositions, is_complete, structure_payload
    from own_items.pricing import budget_engine_values

    from input_values.substitutions import structure_payloads, substituted_codes, substitutions

    budget = get_object_or_404(Budget, pk=budget_id)
    engine_values = budget_engine_values(budget)
    rows = substitutions(budget)
    replaced = substituted_codes(rows)
    by_base: dict[str, list[dict]] = {}
    for structure in budget.composition_structures.prefetch_related("items"):
        if structure.code in replaced:
            continue
        by_base.setdefault(structure.reference_base_date.isoformat(), []).append(engine_payload(structure))
    # UC-19: as composições próprias valem em todas as data-bases do orçamento;
    # Cotações: as auxiliares substituídas (preço fechado) também.
    own = [
        structure_payload(item)
        for item in budget_compositions(budget)
        if is_complete(item) and item.code not in replaced
    ] + structure_payloads(rows)
    if own:
        bases = {item.isoformat() for item in budget.compositions.values_list("reference_base_date", flat=True)}
        for base in bases | set(by_base):
            dated = {payload["generic_item"] for payload in by_base.get(base, [])}
            by_base.setdefault(base, []).extend(item for item in own if item["generic_item"] not in dated)
    return Response(
        {
            **_data(budget),
            "input_values": [item.engine_data() for item in engine_values.values],
            # UC-19: itens próprios sem preço ou sem reajuste.
            "warnings": [message for _, message in engine_values.issues],
            "compositions_by_base_date": by_base,
        }
    )
