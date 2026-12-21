"""FIT do orçamento: leitura do que está gravado e FIT de cada composição."""

from __future__ import annotations

from decimal import Decimal

from app.domain.models import BudgetCalculationRequest, ValidationIssue
from app.models import Budget
from fit.domain import calculation
from fit.models import BudgetFit


def default_settings(budget: Budget) -> calculation.FitSettings:
    """Sem registro: contagem e alvo no ano da data-base (sem projeção)."""
    year = budget.monetary_base_date.year
    return calculation.FitSettings(base_year=year, target_year=year)


def load(budget: Budget) -> tuple[BudgetFit | None, calculation.FitResult]:
    """Registro gravado (ou None) e o cálculo do FIT."""
    record = (
        BudgetFit.objects.prefetch_related("stretches", "urban_centers")
        .filter(budget=budget)
        .first()
    )
    if record is None:
        return None, calculation.calculate(default_settings(budget), ())

    return record, calculation.calculate(
        calculation.FitSettings(
            method=record.method,
            base_year=record.base_year,
            target_year=record.target_year,
            growth_rate=record.growth_rate,
        ),
        [
            calculation.Stretch(
                snv=item.snv,
                start=item.start,
                end=item.end,
                length_km=item.length_km,
                base_vmd=item.base_vmd,
            )
            for item in record.stretches.all()
        ],
        [
            calculation.UrbanCenter(
                city=item.city,
                perimeter_km=item.perimeter_km,
                factor=item.factor,
            )
            for item in record.urban_centers.all()
        ],
    )


def fit_percentages(
    request: BudgetCalculationRequest,
) -> tuple[dict[tuple[str, str], Decimal], list[ValidationIssue]]:
    """FIT de cada composição do pedido de cálculo (provedor do CalculateBudget).

    Chave: (id do serviço, código da composição). Só orçamento com FIT
    gravado e só as composições marcadas (fit_applies) recebem o FIT; as
    demais ficam de fora do dicionário (FIT 0). Se o mesmo código aparece
    duas vezes no serviço, basta uma marcada.
    """
    if not request.budget_id:
        return {}, []

    budget = Budget.objects.filter(pk=request.budget_id).first()
    if budget is None:
        return {}, []

    record, result = load(budget)
    if record is None or result.fit <= 0:
        return {}, []

    issues = [
        ValidationIssue(
            code=issue.code,
            severity=issue.severity,
            entity="BudgetFit",
            entity_id=issue.entity_id or str(budget.pk),
            message=issue.message,
        )
        for issue in result.issues
    ]

    if "fit_applies" in request.overrides:
        marked = {key for key, applies in request.overrides["fit_applies"].items() if applies}
    elif budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
        # No cálculo consolidado, a seleção FIT do orçamento não é mais a fonte
        # de verdade: cada plano usa a sua seleção (resolvida em plan_calculation_request).
        marked = set()
    else:
        marked = {
            (str(service_id), code)
            for service_id, code in budget.compositions.filter(fit_applies=True).values_list(
                "service_id", "composition_id"
            )
        }

    return (
        {
            (str(service.id), item.composition_id): result.fit
            for service in request.services
            for item in service.compositions
            if (str(service.id), item.composition_id) in marked
        },
        issues,
    )
