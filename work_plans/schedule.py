"""UC-12: cronograma do plano de trabalho (1:1) e o do orçamento como soma.

O cronograma do plano é o do orçamento (UC-06) restrito aos serviços que o
plano mede, com o valor de cada serviço vindo do cálculo do plano (as
quantidades do plano). Com o orçamento em quantity_source=WORK_PLANS, o
cronograma do orçamento é a soma, mês a mês do calendário, dos cronogramas
dos planos (só leitura).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction

from app.api.schedule_views import issue_data, schedule_block, totals_data
from app.application.schedule import (
    PERCENT,
    ScheduleError,
    ScheduleServiceRow,
    add_months,
    build_totals,
    even_distribution,
    first_of_month,
    schedule_months,
    validate_percentages,
)
from app.models import Budget, BudgetService
from work_plans import application
from work_plans.models import WorkPlan, WorkPlanSchedule, WorkPlanScheduleDistribution

HUNDRED = Decimal("100")


def get_calculate_budget():
    from app.api.views import get_calculate_budget as default

    return default()


def stored_percentages(schedule: WorkPlanSchedule) -> dict[int, tuple]:
    stored: dict[int, list] = {}
    for item in schedule.distributions.order_by("service_id", "month"):
        stored.setdefault(item.service_id, []).append(item.percentage)
    return {service_id: tuple(values) for service_id, values in stored.items()}


def planned_services(plan: WorkPlan, quantities: dict[int, Decimal]) -> list[BudgetService]:
    """Serviços do orçamento que o plano mede com quantidade, na ordem do orçamento."""
    return [
        service
        for service in plan.budget.services.order_by("label", "id")
        if quantities.get(service.pk, Decimal("0")) > 0
    ]


@dataclass
class PlanScheduleResult:
    plan: WorkPlan
    schedule: WorkPlanSchedule | None
    calculation_id: str | None
    block: dict | None
    issues: list


def plan_schedule(plan: WorkPlan, calculate=None) -> PlanScheduleResult:
    schedule = WorkPlanSchedule.objects.filter(plan=plan).first()
    if schedule is None:
        return PlanScheduleResult(plan, None, None, None, [])
    ner = application.budget_ner(plan.budget)
    quantities = application.plan_quantities(plan, ner)
    calculation_id, calculated, issues = (calculate or get_calculate_budget()).execute(
        application.plan_calculation_request(plan, ner)
    )
    block = schedule_block(
        schedule,
        planned_services(plan, quantities),
        stored_percentages(schedule),
        calculated,
        quantities=quantities,
    )
    return PlanScheduleResult(plan, schedule, calculation_id, block, issues)


def plan_schedule_data(plan: WorkPlan) -> dict:
    result = plan_schedule(plan)
    budget = plan.budget
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "plan_id": plan.pk,
        "plan_name": plan.name,
        "plan_start_date": plan.start_date.isoformat(),
        "plan_end_date": plan.end_date.isoformat(),
        "calculation_id": result.calculation_id,
        "monetary_base_date": budget.monetary_base_date.isoformat(),
        "schedule": result.block,
        "issues": [issue_data(issue) for issue in result.issues],
    }


def save_plan_schedule(plan: WorkPlan, payload: dict) -> None:
    duration = payload["duration_months"]
    start_month: date = first_of_month(payload["start_month"])
    quantities = application.plan_quantities(plan, application.budget_ner(plan.budget))
    services = {service.pk: service for service in planned_services(plan, quantities)}

    received: dict[int, tuple] = {}
    for item in payload.get("distributions", []):
        service = services.get(item["service_id"])
        if service is None:
            raise ScheduleError(f"O serviço {item['service_id']} não é medido neste plano.")
        if service.pk in received:
            raise ScheduleError(f"O serviço {service.code} aparece mais de uma vez.")
        received[service.pk] = validate_percentages(item["percentages"], duration, service.code)

    schedule = WorkPlanSchedule.objects.filter(plan=plan).first()
    stored = stored_percentages(schedule) if schedule is not None else {}
    final: dict[int, tuple] = {}
    for service_id in services:
        if service_id in received:
            final[service_id] = received[service_id]
        elif len(stored.get(service_id, ())) == duration:
            final[service_id] = stored[service_id]
        else:
            final[service_id] = even_distribution(duration)

    with transaction.atomic():
        schedule, _ = WorkPlanSchedule.objects.update_or_create(
            plan=plan, defaults={"duration_months": duration, "start_month": start_month}
        )
        schedule.distributions.all().delete()
        WorkPlanScheduleDistribution.objects.bulk_create(
            WorkPlanScheduleDistribution(schedule=schedule, service_id=service_id, month=month, percentage=percentage)
            for service_id, percentages in final.items()
            for month, percentage in enumerate(percentages, start=1)
        )
        schedule.save(update_fields=["updated_at"])


def _month_index(start: date, month: date) -> int:
    return (month.year - start.year) * 12 + (month.month - start.month)


def aggregated_budget_schedule(budget: Budget) -> dict:
    """Soma dos cronogramas dos planos, mês a mês do calendário."""
    calculate = get_calculate_budget()
    plans = list(budget.work_plans.select_related("budget", "source_plan").prefetch_related("services"))
    results = [plan_schedule(plan, calculate) for plan in plans]
    scheduled = [result for result in results if result.block is not None]

    issues = []
    for result in results:
        issues.extend(issue_data(issue) for issue in result.issues)
        if result.block is None:
            issues.append(
                {
                    "code": "WORK_PLAN_WITHOUT_SCHEDULE",
                    "severity": "WARNING",
                    "entity": "WorkPlan",
                    "entity_id": str(result.plan.pk),
                    "message": (
                        f"O plano {result.plan.name} não tem cronograma: os valores dele "
                        "ficam fora do cronograma do orçamento."
                    ),
                }
            )

    base = {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "calculation_id": None,
        "monetary_base_date": budget.monetary_base_date.isoformat(),
        "aggregated": True,
        "plans": [
            {
                "plan_id": result.plan.pk,
                "name": result.plan.name,
                "start_month": result.block["start_month"] if result.block else None,
                "duration_months": result.block["duration_months"] if result.block else None,
                "total_value": (result.block["totals"] or {}).get("total_value") if result.block else None,
            }
            for result in results
        ],
        "issues": issues,
    }
    if not scheduled:
        return {**base, "schedule": None}

    start = min(result.schedule.start_month for result in scheduled)
    end = max(add_months(result.schedule.start_month, result.schedule.duration_months - 1) for result in scheduled)
    duration = _month_index(start, end) + 1
    calculated = all(result.block["totals"] is not None for result in scheduled)

    values: dict[int, list[Decimal]] = {}
    quantities: dict[int, Decimal] = {}
    for result in scheduled:
        offset = _month_index(start, result.schedule.start_month)
        for row in result.block["services"]:
            service_id = row["service_id"]
            quantities[service_id] = quantities.get(service_id, Decimal("0")) + Decimal(row["quantity"])
            monthly = values.setdefault(service_id, [Decimal("0.00")] * duration)
            for index, value in enumerate(row["values"] or ()):
                monthly[offset + index] += value

    rows = []
    for service in budget.services.order_by("label", "id"):
        if service.pk not in values:
            continue
        monthly = values[service.pk]
        total = sum(monthly, Decimal("0.00")) if calculated else None
        percentages = tuple(
            (value / total * HUNDRED).quantize(PERCENT, rounding=ROUND_HALF_UP) if total else Decimal("0.0000")
            for value in monthly
        )
        rows.append(
            ScheduleServiceRow(
                service_id=service.pk,
                code=service.code,
                description=service.description,
                unit=service.unit,
                quantity=quantities[service.pk],
                total_value=total,
                percentages=percentages,
                values=tuple(monthly) if calculated else None,
            )
        )

    totals = build_totals(rows, duration) if calculated else None
    updated = max(result.schedule.updated_at for result in scheduled)
    return {
        **base,
        "schedule": {
            "duration_months": duration,
            "start_month": start.isoformat(),
            "updated_at": updated.isoformat(),
            "months": [
                {"number": m.number, "date": m.date.isoformat(), "label": m.label}
                for m in schedule_months(start, duration)
            ],
            "services": [
                {
                    "service_id": row.service_id,
                    "code": row.code,
                    "description": row.description,
                    "unit": row.unit,
                    "quantity": row.quantity,
                    "total_value": row.total_value,
                    "percentages": list(row.percentages),
                    "values": list(row.values) if row.values is not None else None,
                    "default_distribution": False,
                }
                for row in rows
            ],
            "totals": totals_data(totals),
        },
    }
