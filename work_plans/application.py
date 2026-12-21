"""UC-12: medições resolvidas, soma no orçamento, cálculo e cronograma."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from django.db import transaction

from app.models import Budget, BudgetComposition, BudgetService
from work_plans import domain
from work_plans.models import WorkPlan, WorkPlanCompositionFit, WorkPlanService


def budget_ner(budget: Budget):
    """NER do cálculo vinculado ao orçamento (UC-4), ou None."""
    workload = getattr(budget, "mowing_workload", None)
    try:
        return workload.calculation.ner if workload is not None else None
    except Exception:  # vínculo sem cálculo
        return None


def resolve_source(plan: WorkPlan) -> WorkPlan:
    """Plano de onde vêm as medições: o próprio ou, na repetição, o de origem
    (seguindo a cadeia, sem laços)."""
    seen = {plan.pk}
    current = plan
    while current.mode == WorkPlan.Mode.REPEAT and current.source_plan_id:
        if current.source_plan_id in seen:
            break
        seen.add(current.source_plan_id)
        current = current.source_plan
    return current


def would_loop(plan: WorkPlan, source: WorkPlan) -> bool:
    current, seen = source, set()
    while current is not None and current.pk not in seen:
        if current.pk == plan.pk:
            return True
        seen.add(current.pk)
        current = current.source_plan if current.mode == WorkPlan.Mode.REPEAT else None
    return False


def measurements(plan: WorkPlan) -> dict[int, WorkPlanService]:
    """Medições efetivas do plano, por id do serviço do orçamento."""
    source = resolve_source(plan)
    if source.mode == WorkPlan.Mode.REPEAT:
        return {}
    return {item.service_id: item for item in source.services.all()}


def plan_fit_flags(plan: WorkPlan) -> dict[tuple[str, str], bool]:
    """FIT efetivo do plano; planos em repetição herdam a seleção da origem."""
    source = resolve_source(plan)
    return {
        (str(item.composition.service_id), item.composition.composition_id): True
        for item in source.composition_fit_flags.select_related("composition").all()
    }


def save_plan_fit_flags(plan: WorkPlan, flags: list[dict]) -> None:
    """Grava a seleção FIT de composições próprias do plano."""
    for item in flags:
        composition = BudgetComposition.objects.get(pk=item["composition_id"], budget_id=plan.budget_id)
        record, _ = WorkPlanCompositionFit.objects.get_or_create(plan=plan, composition=composition)
        if item["fit_applies"]:
            continue
        record.delete()


def to_measurement(item: WorkPlanService) -> domain.Measurement:
    return domain.Measurement(
        quantity_mode=item.quantity_mode,
        inventory_quantity=item.inventory_quantity,
        effort_source=item.effort_source,
        effort_level=item.effort_level,
        direct_quantity=item.direct_quantity,
    )


def work_quantities(plan: WorkPlan, ner) -> dict[int, tuple[WorkPlanService, domain.WorkQuantity]]:
    return {
        service_id: (item, domain.work_quantity(to_measurement(item), ner))
        for service_id, item in measurements(plan).items()
    }


def plan_quantities(plan: WorkPlan, ner) -> dict[int, Decimal]:
    return {service_id: work.quantity for service_id, (_, work) in work_quantities(plan, ner).items()}


def refresh_item_quantities(budget: Budget) -> None:
    """Regrava a quantidade calculada de cada medição (o NER pode ter mudado)."""
    ner = budget_ner(budget)
    for item in WorkPlanService.objects.filter(plan__budget=budget):
        quantity = domain.work_quantity(to_measurement(item), ner).quantity
        if item.quantity != quantity:
            item.quantity = quantity
            item.save(update_fields=["quantity", "updated_at"])


def budget_sums(budget: Budget) -> dict[int, Decimal]:
    """Soma das quantidades de todos os planos (repetições contam de novo)."""
    ner = budget_ner(budget)
    sums: dict[int, Decimal] = {}
    for plan in budget.work_plans.select_related("source_plan").prefetch_related("services"):
        for service_id, quantity in plan_quantities(plan, ner).items():
            sums[service_id] = sums.get(service_id, Decimal("0")) + quantity
    return sums


@transaction.atomic
def sync_budget_quantities(budget: Budget) -> list[int]:
    """Com quantity_source=WORK_PLANS, a quantidade de cada serviço do
    orçamento vira a soma dos planos. Devolve os ids alterados."""
    budget = Budget.objects.select_related("mowing_workload__calculation").get(pk=budget.pk)
    refresh_item_quantities(budget)
    if budget.quantity_source != Budget.QuantitySource.WORK_PLANS:
        return []
    sums = budget_sums(budget)
    changed = []
    for service in BudgetService.objects.filter(budget=budget):
        total = sums.get(service.pk, Decimal("0"))
        if service.quantity != total:
            service.quantity = total
            service.save(update_fields=["quantity", "updated_at"])
            changed.append(service.pk)
    return changed


def materialize(plan: WorkPlan) -> None:
    """Repetição → independente: copia as medições da origem."""
    copies = [
        WorkPlanService(
            plan=plan,
            service_id=item.service_id,
            quantity_mode=item.quantity_mode,
            inventory_quantity=item.inventory_quantity,
            inventory_unit=item.inventory_unit,
            effort_source=item.effort_source,
            effort_level=item.effort_level,
            effort_unit=item.effort_unit,
            direct_quantity=item.direct_quantity,
            quantity=item.quantity,
            justification=item.justification,
        )
        for item in measurements(plan).values()
    ]
    plan.services.all().delete()
    WorkPlanService.objects.bulk_create(copies)

    source = resolve_source(plan)
    WorkPlanCompositionFit.objects.filter(plan=plan).delete()
    WorkPlanCompositionFit.objects.bulk_create([
        WorkPlanCompositionFit(plan=plan, composition_id=item.composition_id)
        for item in source.composition_fit_flags.all()
    ])


def plan_calculation_request(plan: WorkPlan, ner=None):
    """Pedido de cálculo do orçamento com as quantidades do plano: serviços
    que o plano não mede ficam fora (aviso). Composições, BDI, FIT e
    transportes são os do orçamento."""
    from app.api.abc_views import budget_calculation_request

    budget = plan.budget
    quantities = plan_quantities(plan, budget_ner(budget) if ner is None else ner)
    request = budget_calculation_request(budget)
    services = tuple(
        replace(service, quantity=quantities.get(int(service.id), Decimal("0")))
        for service in request.services
    )
    fit_flags = plan_fit_flags(plan)
    return replace(
        request,
        services=services,
        skip_zero_quantity=True,
        overrides={**request.overrides, "fit_applies": fit_flags},
    )
