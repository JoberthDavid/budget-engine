"""Composição própria da mobilização (UC-16).

Ao gravar a tela da mobilização, o orçamento ganha (ou atualiza) a
composição "Mobilização e desmobilização de equipamentos" (unidade un,
produção 1), com uma linha EQ por veículo, utilização 1 (custo horário
produtivo) e quantidade em horas de ida e volta:

- veículo autopropelido: horas de ida × quantidade × 2;
- transportador: horas do conjunto (ida carregado, volta vazio e carga)
  × quantidade × 2, somadas por código de transportador.

O equipamento levado no transportador não entra: a composição tem só os
veículos. Na primeira vez, a composição entra num serviço novo (código
MOB, quantidade 1) com fator 1 e, havendo planos de trabalho, com uma
medição direta de 1 no primeiro plano independente. Depois disso, o fator,
o BDI e as quantidades ficam como o usuário deixar: gravar a mobilização
de novo só refaz as linhas da composição.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction

from app.models import Budget, BudgetComposition, BudgetService
from asphalt.application import transport_reference
from mobilization.domain import calculation
from mobilization.models import MobilizationComposition
from own_items import compositions as own_compositions
from own_items import domain as own_domain
from own_items.models import OwnItem
from work_plans import application as plans
from work_plans.models import WorkPlan, WorkPlanService

HOURS = Decimal("0.0001")
ONE = Decimal(1)
TWO = Decimal(2)
DESCRIPTION = "Mobilização e desmobilização de equipamentos"
SERVICE_CODE = "MOB"


@dataclass
class Synced:
    record: MobilizationComposition | None
    created: bool = False
    messages: list[str] = field(default_factory=list)


def composition_rows(report) -> list[dict]:
    """Linhas EQ da composição a partir do relatório da mobilização."""
    rows: dict[str, dict] = {}

    def add(code: str, description: str, hours: Decimal) -> None:
        if hours <= 0:
            return
        row = rows.setdefault(
            code,
            {
                "input_group": "EQ",
                "code": code,
                "description": (description or code)[:500],
                "unit": "h",
                "quantity": Decimal(0),
                "input_use": ONE,
                "proprietary_item": "",
            },
        )
        row["quantity"] += hours

    for line in report.equipments:
        if not line.quantity or line.mode == calculation.EXCLUDED:
            continue
        if line.mode == calculation.SELF_PROPELLED:
            add(line.code, line.description, line.cost.equipment_hours * line.quantity * TWO)
        elif line.transporter is not None:
            add(line.transporter.code, line.transporter.description, line.cost.transporter_hours * line.quantity * TWO)

    for row in rows.values():
        row["quantity"] = row["quantity"].quantize(HOURS)
    # Autopropelidos e transportadores na ordem do código.
    return [rows[code] for code in sorted(rows)]


def _new_composition(budget: Budget, user_id) -> OwnItem:
    project = budget.project
    codes = OwnItem.objects.filter(own_domain.project_domain_q(project)).values_list("code", flat=True)
    return OwnItem.objects.create(
        kind=OwnItem.Kind.COMPOSITION,
        code=own_domain.next_code(OwnItem.Kind.COMPOSITION, list(codes)),
        description=f"{DESCRIPTION} - orçamento {budget.pk}"[:250],
        unit="un",
        team_id=project.team_id,
        owner_user_id=project.owner_user_id,
        production=ONE,
        created_by_user_id=user_id,
        updated_by_user_id=user_id,
    )


def _default_bdi_id(budget: Budget):
    """O BDI do orçamento quando há um só; com vários, fica sem (o usuário escolhe)."""
    ids = list(budget.budget_bdis.values_list("pk", flat=True)[:2])
    return ids[0] if len(ids) == 1 else None


def _repeated_ids(budget: Budget) -> set[int]:
    """Planos que algum outro repete (direta ou indiretamente)."""
    repeated = set()
    for plan in budget.work_plans.all():
        current = plan
        seen = {plan.pk}
        while current.mode == WorkPlan.Mode.REPEAT and current.source_plan_id and current.source_plan_id not in seen:
            repeated.add(current.source_plan_id)
            seen.add(current.source_plan_id)
            current = current.source_plan
    return repeated


def _plan_for(budget: Budget) -> tuple[WorkPlan | None, str | None]:
    independent = list(budget.work_plans.filter(mode=WorkPlan.Mode.INDEPENDENT).order_by("start_date", "pk"))
    if not independent:
        return None, None
    repeated = _repeated_ids(budget)
    alone = [plan for plan in independent if plan.pk not in repeated]
    if alone:
        return alone[0], None
    plan = independent[0]
    return plan, (
        f"O plano {plan.name} é repetido por outro plano: na soma dos planos, a mobilização conta mais de uma vez. "
        "Ajuste a medição nos planos de trabalho."
    )


def _add_to_plan(budget: Budget, service: BudgetService, messages: list[str]) -> None:
    if WorkPlanService.objects.filter(plan__budget=budget, service=service).exists():
        return
    plan, warning = _plan_for(budget)
    if plan is None:
        if budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
            messages.append(
                "O orçamento soma os planos de trabalho e não há plano independente: inclua a mobilização "
                "num plano para ela entrar no cálculo."
            )
        return
    WorkPlanService.objects.create(
        plan=plan,
        service=service,
        quantity_mode=WorkPlanService.QuantityMode.DIRECT,
        direct_quantity=ONE,
        quantity=ONE,
        inventory_unit=service.unit,
        justification="Mobilização e desmobilização: uma vez no contrato.",
    )
    messages.append(f"Mobilização incluída no plano de trabalho {plan.name} com quantidade 1.")
    if warning:
        messages.append(warning)


def sync(budget: Budget, report, *, user_id=None) -> Synced:
    """Cria ou atualiza a composição da mobilização e a põe no orçamento."""
    rows = composition_rows(report)
    record = MobilizationComposition.objects.filter(budget=budget).select_related("main", "service").first()
    if report.total_cost is None:
        return Synced(record, messages=[
            "A composição da mobilização não foi atualizada: o cálculo da mobilização está incompleto "
            "(veja os avisos)."
        ])
    if not rows:
        return Synced(record, messages=[
            "A composição da mobilização não foi atualizada: nenhum veículo se desloca "
            "(informe a distância da base até a obra e os equipamentos)."
        ])

    messages: list[str] = []
    with transaction.atomic():
        record = (
            MobilizationComposition.objects.select_for_update(of=("self",)).filter(budget=budget)
            .select_related("main", "service").first()
        )
        created = record is None
        if created:
            record = MobilizationComposition(budget=budget, main=_new_composition(budget, user_id))
        main = record.main
        main.production = ONE
        main.updated_by_user_id = user_id
        main.save()
        own_compositions.replace_items(main, rows)

        service = record.service
        if service is None or service.budget_id != budget.pk:
            # Primeira vez (ou o serviço foi apagado): serviço novo com quantidade 1.
            in_budget = budget.compositions.filter(composition_id=main.code).select_related("service").first()
            service = in_budget.service if in_budget else BudgetService.objects.create(
                budget=budget, code=SERVICE_CODE, description=DESCRIPTION, unit="un", quantity=ONE,
            )
        record.service = service
        record.save()

        budget_composition = service.compositions.filter(composition_id=main.code).first()
        if budget_composition is None:
            BudgetComposition.objects.create(
                budget=budget,
                service=service,
                composition_id=main.code,
                unit=main.unit,
                reference_base_date=transport_reference(budget),
                factor=ONE,
                budget_bdi_id=_default_bdi_id(budget),
            )
            messages.append(f"Composição {main.code} incluída no serviço {service.code} com fator 1.")
        elif not budget_composition.unit:
            budget_composition.unit = main.unit
            budget_composition.save(update_fields=["unit"])
        _add_to_plan(budget, service, messages)
    plans.sync_budget_quantities(budget)
    return Synced(record, created=created, messages=messages)
