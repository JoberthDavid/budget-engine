"""FIT do orçamento: leitura do que está gravado e FIT de cada serviço."""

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
        BudgetFit.objects.prefetch_related("stretches", "urban_centers", "services")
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


def applies_to(record: BudgetFit | None, service_id) -> bool:
    if record is None:
        return False
    if record.all_services:
        return True
    return any(str(service.pk) == str(service_id) for service in record.services.all())


def fit_percentages(
    request: BudgetCalculationRequest,
) -> tuple[dict[str, Decimal], list[ValidationIssue]]:
    """FIT de cada serviço do pedido de cálculo (provedor do CalculateBudget).

    Só orçamento gravado tem FIT. Serviços fora do FIT ficam de fora do
    dicionário (FIT 0).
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

    return (
        {
            str(service.id): result.fit
            for service in request.services
            if applies_to(record, service.id)
        },
        issues,
    )
