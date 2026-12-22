"""UC-03 e UC-07: curvas ABC das composições e dos insumos.

GET budgets/<id>/abc/compositions?a_limit=80&b_limit=95
GET budgets/<id>/abc/inputs?group=MA|MO|EQ&a_limit=80&b_limit=95

Calcula o orçamento gravado (mesmo cálculo do POST /budgets/calculate,
com o BDI de cada composição), agrupa pela composição e ordena pelo custo
total. Com issue CRITICAL não há custo, e por isso não há curva: a
resposta traz "curve": null e as issues.
"""

from decimal import Decimal, InvalidOperation

from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.adapters.composition_engine import CompositionEngineAdapter
from app.adapters.composition_inputs_cache import DjangoCompositionInputsCache
from app.api.views import get_calculate_budget
from app.application.abc_inputs import (
    GROUPS,
    AbcInputsResult,
    build_input_curves,
    value_compositions,
)
from app.application.abc_curve import (
    DEFAULT_A_LIMIT,
    DEFAULT_B_LIMIT,
    AbcCompositionCurve,
    build_composition_curve,
)
from app.domain.models import (
    BudgetCalculationRequest,
    CompositionItemInput,
    CompositionStructureInput,
    InputValueInput,
    ServiceItemInput,
)
from app.models import Budget, BudgetComposition, BudgetService
from security.authentication import ManifoldJWTAuthentication


class HasBudgetABCScope(_MethodScope):
    method_scopes = {"GET": "budgets:budgets:read"}


def get_composition_inputs():
    """Porta dos insumos valorizados (trocada nos testes)."""
    return CompositionEngineAdapter()


def get_composition_inputs_cache():
    """Cache dos insumos valorizados por composição."""
    return DjangoCompositionInputsCache()


def budget_input_values(budget: Budget) -> tuple[InputValueInput, ...]:
    """Valores de insumo do orçamento (13, passo 1) e itens próprios com
    preço no projeto (UC-19), reajustados até a data-base."""
    from own_items.pricing import budget_engine_values

    return budget_engine_values(budget).values


def budget_composition_structures(budget: Budget) -> tuple[CompositionStructureInput, ...]:
    """Estruturas de composição gravadas no orçamento (13, passo 2) e as
    composições próprias que ele usa (UC-19), estas em qualquer data-base."""
    from input_values.structures import engine_payload
    from input_values.substitutions import structure_payloads, substituted_codes, substitutions
    from own_items.compositions import ANY_BASE_DATE, budget_compositions, is_complete, structure_payload

    rows = substitutions(budget)
    # Cotações: a auxiliar substituída vale com preço fechado em qualquer
    # data-base, no lugar de estruturas gravadas ou copiadas na finalização.
    replaced = substituted_codes(rows)
    return (
        tuple(
            CompositionStructureInput(
                code=structure.code,
                reference_base_date=structure.reference_base_date.isoformat(),
                payload=engine_payload(structure),
            )
            for structure in budget.composition_structures.prefetch_related("items")
            if structure.code not in replaced
        )
        + tuple(
            CompositionStructureInput(code=item.code, reference_base_date=ANY_BASE_DATE, payload=structure_payload(item))
            for item in budget_compositions(budget)
            if is_complete(item) and item.code not in replaced
        )
        + tuple(
            CompositionStructureInput(code=payload["generic_item"], reference_base_date=ANY_BASE_DATE, payload=payload)
            for payload in structure_payloads(rows)
        )
    )


def budget_calculation_request(
    budget: Budget, *, include_input_values: bool = True
) -> BudgetCalculationRequest:
    """Pedido de cálculo a partir do orçamento gravado.

    Materiais asfálticos chamam com include_input_values=False para descobrir
    os insumos das composições sem recursar pelo preço das próprias substituições.
    """
    return BudgetCalculationRequest(
        budget_id=str(budget.pk),
        project_id=str(budget.project_id),
        source_file_uf=budget.source_file_uf.upper(),
        methodology=budget.methodology,
        type_system=budget.type_system,
        monetary_base_date=budget.monetary_base_date.isoformat(),
        skip_zero_quantity=budget.quantity_source == Budget.QuantitySource.WORK_PLANS,
        input_values=budget_input_values(budget) if include_input_values else (),
        composition_structures=budget_composition_structures(budget),
        services=tuple(
            ServiceItemInput(
                id=str(service.pk),
                code=service.code,
                description=service.description,
                unit=service.unit,
                quantity=service.quantity,
                compositions=tuple(
                    CompositionItemInput(
                        composition_id=composition.composition_id,
                        reference_base_date=composition.reference_base_date.isoformat(),
                        factor=composition.factor,
                        budget_bdi_id=(
                            str(composition.budget_bdi_id)
                            if composition.budget_bdi_id
                            else None
                        ),
                    )
                    for composition in service.compositions.all()
                ),
            )
            for service in budget.services.all()
        ),
    )


def _limit(request, name: str, default: Decimal) -> Decimal:
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return default
    try:
        return Decimal(raw.replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError(f"{name} precisa ser um número.") from exc


def _curve_data(curve: AbcCompositionCurve) -> dict:
    return {
        "a_limit": curve.a_limit,
        "b_limit": curve.b_limit,
        "total_cost": curve.total_cost,
        "total_price": curve.total_price,
        "composition_count": len(curve.items),
        "classes": [
            {
                "classification": summary.classification,
                "count": summary.count,
                "total_cost": summary.total_cost,
                "participation": summary.participation,
            }
            for summary in curve.classes
        ],
        "items": [
            {
                "order": item.order,
                "composition_id": item.composition_id,
                "reference_base_date": item.reference_base_date,
                "quantity": item.quantity,
                "unit_cost": item.unit_cost,
                "total_cost": item.total_cost,
                "total_price": item.total_price,
                "participation": item.participation,
                "accumulated_participation": item.accumulated_participation,
                "classification": item.classification,
                "service_codes": list(item.service_codes),
            }
            for item in curve.items
        ],
    }


def _decimals_as_strings(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _decimals_as_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decimals_as_strings(item) for item in value]
    return value


def _load_budget(budget_id) -> Budget:
    return get_object_or_404(
        Budget.objects.prefetch_related(
            Prefetch(
                "services",
                queryset=BudgetService.objects.prefetch_related(
                    Prefetch(
                        "compositions",
                        queryset=BudgetComposition.objects.order_by("label"),
                    )
                ),
            )
        ),
        pk=budget_id,
    )


def _limits(request) -> tuple[Decimal, Decimal]:
    a_limit = _limit(request, "a_limit", DEFAULT_A_LIMIT)
    b_limit = _limit(request, "b_limit", DEFAULT_B_LIMIT)
    if not (Decimal("0") < a_limit < b_limit <= Decimal("100")):
        raise ValueError("Os limites precisam respeitar 0 < A < B ≤ 100.")
    return a_limit, b_limit


def _issue_data(issue) -> dict:
    return {
        "code": issue.code,
        "severity": issue.severity,
        "entity": issue.entity,
        "entity_id": issue.entity_id,
        "message": issue.message,
    }


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetABCScope])
def budget_abc_compositions(request, budget_id):
    budget = _load_budget(budget_id)

    try:
        a_limit, b_limit = _limits(request)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    calculation_id, calculated, issues = get_calculate_budget().execute(
        budget_calculation_request(budget)
    )

    curve = (
        build_composition_curve(calculated, a_limit=a_limit, b_limit=b_limit)
        if calculated is not None
        else None
    )

    return Response(
        _decimals_as_strings(
            {
                "budget_id": budget.pk,
                "calculation_id": calculation_id,
                "monetary_base_date": budget.monetary_base_date.isoformat(),
                "curve": _curve_data(curve) if curve else None,
                "issues": [_issue_data(issue) for issue in issues],
            }
        )
    )


def _inputs_data(result: AbcInputsResult, groups: tuple[str, ...]) -> dict:
    return {
        "a_limit": result.a_limit,
        "b_limit": result.b_limit,
        "compositions_cost": result.compositions_cost,
        "inputs_cost": result.inputs_cost,
        "fic_cost": result.fic_cost,
        "rounding": result.rounding,
        "group_totals": {curve.group: curve.total_cost for curve in result.groups},
        "groups": [
            {
                "group": curve.group,
                "total_cost": curve.total_cost,
                "input_count": len(curve.items),
                "classes": [
                    {
                        "classification": summary.classification,
                        "count": summary.count,
                        "total_cost": summary.total_cost,
                        "participation": summary.participation,
                    }
                    for summary in curve.classes
                ],
                "items": [
                    {
                        "order": item.order,
                        "code": item.code,
                        "description": item.description,
                        "unit": item.unit,
                        "quantity": item.quantity,
                        "unit_price": item.unit_price,
                        "productive_quantity": item.productive_quantity,
                        "unproductive_quantity": item.unproductive_quantity,
                        "productive_price": item.productive_price,
                        "unproductive_price": item.unproductive_price,
                        "total_cost": item.total_cost,
                        "participation": item.participation,
                        "accumulated_participation": item.accumulated_participation,
                        "classification": item.classification,
                        "composition_codes": list(item.composition_codes),
                    }
                    for item in curve.items
                ],
            }
            for curve in result.groups
            if curve.group in groups
        ],
    }


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetABCScope])
def budget_abc_inputs(request, budget_id):
    """Curva ABC dos insumos, por grupo.

    Sem "group", devolve os três grupos de uma vez: a explosão de todas as
    composições serve às três abas com uma só chamada. A valorização de
    cada composição vem do cache quando existe; "refresh=true" recalcula
    tudo e regrava. Com issue CRITICAL
    (composição que não se calcula) não há curva: "curve" vem null.
    """
    budget = _load_budget(budget_id)

    group = (request.query_params.get("group") or "").upper()
    if group and group not in GROUPS:
        return Response(
            {"detail": "group precisa ser MA, MO ou EQ."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        a_limit, b_limit = _limits(request)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    refresh = (request.query_params.get("refresh") or "").lower() in ("1", "true")

    calculation_request = budget_calculation_request(budget)
    valued, issues, cache_stats = value_compositions(
        calculation_request,
        get_composition_inputs(),
        get_composition_inputs_cache(),
        refresh=refresh,
    )

    result = (
        build_input_curves(calculation_request, valued, a_limit=a_limit, b_limit=b_limit)
        if not issues
        else None
    )

    return Response(
        _decimals_as_strings(
            {
                "budget_id": budget.pk,
                "monetary_base_date": budget.monetary_base_date.isoformat(),
                "curve": _inputs_data(result, (group,) if group else GROUPS) if result else None,
                "issues": [_issue_data(issue) for issue in issues],
                "cache": {
                    "hits": cache_stats.hits,
                    "misses": cache_stats.misses,
                    "refreshed": cache_stats.refreshed,
                },
            }
        )
    )
