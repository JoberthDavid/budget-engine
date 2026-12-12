"""UC-03: curva ABC das composições.

GET budgets/<id>/abc/compositions?a_limit=80&b_limit=95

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
from app.api.views import get_calculate_budget
from app.application.abc_curve import (
    DEFAULT_A_LIMIT,
    DEFAULT_B_LIMIT,
    AbcCompositionCurve,
    build_composition_curve,
)
from app.domain.models import (
    BudgetCalculationRequest,
    CompositionItemInput,
    ServiceItemInput,
)
from app.models import Budget, BudgetComposition, BudgetService
from security.authentication import ManifoldJWTAuthentication


class HasBudgetABCScope(_MethodScope):
    method_scopes = {"GET": "budgets:budgets:read"}


def budget_calculation_request(budget: Budget) -> BudgetCalculationRequest:
    """Pedido de cálculo a partir do orçamento gravado."""
    return BudgetCalculationRequest(
        budget_id=str(budget.pk),
        project_id=str(budget.project_id),
        source_file_uf=budget.source_file_uf.upper(),
        methodology=budget.methodology,
        type_system=budget.type_system,
        monetary_base_date=budget.monetary_base_date.isoformat(),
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


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetABCScope])
def budget_abc_compositions(request, budget_id):
    budget = get_object_or_404(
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

    try:
        a_limit = _limit(request, "a_limit", DEFAULT_A_LIMIT)
        b_limit = _limit(request, "b_limit", DEFAULT_B_LIMIT)
        if not (Decimal("0") < a_limit < b_limit <= Decimal("100")):
            raise ValueError("Os limites precisam respeitar 0 < A < B ≤ 100.")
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
                "issues": [
                    {
                        "code": issue.code,
                        "severity": issue.severity,
                        "entity": issue.entity,
                        "entity_id": issue.entity_id,
                        "message": issue.message,
                    }
                    for issue in issues
                ],
            }
        )
    )
