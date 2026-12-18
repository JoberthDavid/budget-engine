"""PATO do orçamento: leitura, medições resolvidas, aplicação e relatório."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from annual_plans import domain
from annual_plans.models import AnnualWorkPlan, ServicePlan
from app.models import Budget, BudgetService


def budget_ner(budget: Budget) -> int | None:
    """NER do cálculo vinculado ao orçamento (UC-4), ou None."""
    workload = getattr(budget, "mowing_workload", None)
    try:
        return workload.calculation.ner if workload is not None else None
    except Exception:  # vínculo sem cálculo
        return None


def resolve_source(plan: AnnualWorkPlan) -> AnnualWorkPlan:
    """Plano de onde vêm as medições: o próprio ou, na repetição, o de
    origem (seguindo a cadeia, sem laços)."""
    seen = {plan.pk}
    current = plan
    while current.mode == AnnualWorkPlan.Mode.REPEAT and current.source_plan_id:
        if current.source_plan_id in seen:
            break
        seen.add(current.source_plan_id)
        current = current.source_plan
    return current


def measurements(plan: AnnualWorkPlan) -> dict[int, ServicePlan]:
    source = resolve_source(plan)
    if source.mode == AnnualWorkPlan.Mode.REPEAT:
        return {}
    return {item.service_id: item for item in source.service_plans.all()}


def to_measurement(item: ServicePlan) -> domain.Measurement:
    return domain.Measurement(
        quantity_mode=item.quantity_mode,
        inventory_quantity=item.inventory_quantity,
        effort_source=item.effort_source,
        effort_level=item.effort_level,
        direct_quantity=item.direct_quantity,
    )


def work_quantities(plan: AnnualWorkPlan, ner: int | None) -> dict[int, tuple[ServicePlan, domain.WorkQuantity]]:
    return {
        service_id: (item, domain.work_quantity(to_measurement(item), ner))
        for service_id, item in measurements(plan).items()
    }


def would_loop(plan: AnnualWorkPlan, source: AnnualWorkPlan) -> bool:
    current, seen = source, set()
    while current is not None and current.pk not in seen:
        if current.pk == plan.pk:
            return True
        seen.add(current.pk)
        current = current.source_plan if current.mode == AnnualWorkPlan.Mode.REPEAT else None
    return False


def materialize(plan: AnnualWorkPlan) -> None:
    """Repetição → independente: copia as medições da origem."""
    copies = [
        ServicePlan(
            plan=plan,
            service_id=item.service_id,
            quantity_mode=item.quantity_mode,
            inventory_quantity=item.inventory_quantity,
            inventory_unit=item.inventory_unit,
            effort_source=item.effort_source,
            effort_level=item.effort_level,
            effort_unit=item.effort_unit,
            direct_quantity=item.direct_quantity,
            justification=item.justification,
        )
        for item in measurements(plan).values()
    ]
    plan.service_plans.all().delete()
    ServicePlan.objects.bulk_create(copies)


@dataclass
class ApplyResult:
    updated: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)


def apply_to_budget(plan: AnnualWorkPlan) -> ApplyResult:
    """Grava a quantidade de trabalho de cada serviço medido no orçamento.

    Serviços sem medição ficam como estão; quantidade zero também (o
    cálculo do orçamento recusa serviço com quantidade zero)."""
    result = ApplyResult()
    ner = budget_ner(plan.budget)
    with transaction.atomic():
        services = {s.pk: s for s in BudgetService.objects.select_for_update().filter(budget=plan.budget)}
        for service_id, (_, work) in work_quantities(plan, ner).items():
            service = services.get(service_id)
            if service is None:
                continue
            if work.quantity <= 0:
                result.skipped.append({"service_id": service_id, "code": service.code, "reason": "ZERO_QUANTITY"})
                continue
            previous = service.quantity
            if previous != work.quantity:
                service.quantity = work.quantity
                service.save(update_fields=["quantity", "updated_at"])
            result.updated.append(
                {"service_id": service_id, "code": service.code, "previous_quantity": previous, "quantity": work.quantity}
            )
        plan.applied_at = timezone.now()
        plan.save(update_fields=["applied_at", "updated_at"])
    return result


def unit_values(budget: Budget, calculate) -> tuple[dict, list]:
    """Custo e preço unitários de cada composição do orçamento, pelo cálculo
    do orçamento (o mesmo do calcular-orcamento): {(id do serviço, posição
    da composição no serviço): (custo unitário, preço unitário)}."""
    from app.api.abc_views import budget_calculation_request

    request = budget_calculation_request(budget)
    _, calculated, issues = calculate.execute(request)
    if calculated is None:
        return {}, issues
    values = {}
    for service in calculated.services:
        for index, composition in enumerate(service.compositions):
            values[(service.id, index)] = (
                composition.unit_cost,
                composition.unit_price if composition.unit_price is not None else composition.unit_cost,
            )
    return values, issues


def ordered_services(budget: Budget):
    return (
        budget.services.select_related("group")
        .prefetch_related("compositions")
        .order_by(
            F("group__position").asc(nulls_last=True), F("group__code").asc(nulls_last=True), "label", "pk"
        )
    )


def report(budget: Budget, calculate) -> dict:
    """Custo e preço de cada plano: por serviço, grupo e total."""
    plans = list(budget.annual_plans.select_related("source_plan").prefetch_related("service_plans"))
    values, issues = unit_values(budget, calculate)
    ner = budget_ner(budget)
    services = list(ordered_services(budget))
    failed = any(issue.severity == "CRITICAL" for issue in issues)

    plan_rows = []
    for plan in plans:
        works = work_quantities(plan, ner)
        groups: dict = {}
        total_cost = total_price = Decimal("0.00")
        for service in services:
            if service.pk not in works:
                continue
            _, work = works[service.pk]
            cost = price = Decimal("0.00")
            compositions = []
            for index, composition in enumerate(service.compositions.all()):
                quantity = domain.composition_quantity(work.quantity, composition.factor)
                unit_cost, unit_price = values.get((str(service.pk), index), (None, None))
                line_cost = None if unit_cost is None else domain.money(quantity, unit_cost)
                line_price = None if unit_price is None else domain.money(quantity, unit_price)
                cost += line_cost or 0
                price += line_price or 0
                compositions.append(
                    {
                        "id": composition.pk,
                        "composition_id": composition.composition_id,
                        "factor": composition.factor,
                        "quantity": quantity,
                        "unit_cost": unit_cost,
                        "unit_price": unit_price,
                        "total_cost": line_cost,
                        "total_price": line_price,
                    }
                )
            key = service.group_id
            group = groups.setdefault(
                key,
                {
                    "group_id": key,
                    "code": service.group.code if service.group else "",
                    "description": service.group.description if service.group else "Sem grupo",
                    "total_cost": Decimal("0.00"),
                    "total_price": Decimal("0.00"),
                    "services": [],
                },
            )
            group["services"].append(
                {
                    "service_id": service.pk,
                    "code": service.code,
                    "description": service.description,
                    "unit": service.unit,
                    "work_quantity": work.quantity,
                    "total_cost": cost,
                    "total_price": price,
                    "compositions": compositions,
                }
            )
            group["total_cost"] += cost
            group["total_price"] += price
            total_cost += cost
            total_price += price
        plan_rows.append(
            {
                "plan_id": plan.pk,
                "year": plan.year,
                "start_date": plan.start_date.isoformat(),
                "end_date": plan.end_date.isoformat(),
                "mode": plan.mode,
                "measured_services": len(works),
                "unmeasured_services": len(services) - len([s for s in services if s.pk in works]),
                "groups": list(groups.values()),
                "total_cost": total_cost,
                "total_price": total_price,
            }
        )

    return {
        "budget_id": budget.pk,
        "calculated": not failed,
        "plans": plan_rows if not failed else [],
        "total_cost": sum((row["total_cost"] for row in plan_rows), Decimal("0.00")) if not failed else None,
        "total_price": sum((row["total_price"] for row in plan_rows), Decimal("0.00")) if not failed else None,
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
