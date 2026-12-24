"""Composição própria do canteiro de conservação rodoviária (contêiner).

Manual de Custos de Infraestrutura de Transportes, Vol. 06, 3.6.4,
Equação 16:

    CCR = [P/n × (k2 × Σ QCi × CCi) + AT × FEAT × CMCC] × Cp

A composição (unidade un, produção 1) tem uma linha por tipo de contêiner
(material SICRO, preço CCi do orçamento) com quantidade
P/n × k2 × Cp × ΣQCi, e uma linha do terreno: o item próprio do CMCC
(material, m², preço informado na tela) com quantidade AT × FEAT × Cp.
O custo unitário da composição é o CCR.

Na primeira vez, a composição entra num serviço novo (CAN, quantidade 1,
un) com fator 1 e, havendo planos de trabalho, com medição direta de 1 no
primeiro plano independente. Criar de novo refaz as linhas e o preço do
CMCC; fator, BDI e quantidades ficam como o usuário deixar.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction

from app.models import Budget, BudgetComposition, BudgetService, Canteiro, CanteiroComposition
from app.month_year import month_year
from asphalt.application import transport_reference
from mobilization.compositions import _default_bdi_id, _plan_for
from own_items import compositions as own_compositions
from own_items import domain as own_domain
from own_items.models import OwnItem, OwnItemPrice
from quotations.domain.sicro import PricebookError
from work_plans import application as plans
from work_plans.models import WorkPlanService

QUANTITY = Decimal("0.0000001")
ONE = Decimal(1)
DESCRIPTION = "Canteiro de obras de conservação rodoviária (contêiner)"
SERVICE_CODE = "CAN"
SERVICE_DESCRIPTION = "Instalação de canteiro de obras"
EQUATION = "Manual de Custos de Infraestrutura de Transportes, Vol. 06, 3.6.4, Equação 16"


class CanteiroCompositionError(Exception):
    pass


@dataclass
class Created:
    record: CanteiroComposition
    created: bool
    messages: list[str] = field(default_factory=list)


def problems(canteiro: Canteiro) -> list[str]:
    """O que falta para criar a composição (vazio = pode criar)."""
    missing = []
    if canteiro.duration_months is None:
        missing.append("o prazo da obra (P): configure o cronograma do orçamento")
    if canteiro.cp is None:
        missing.append("o Cp: informe a extensão do segmento ou o próprio Cp")
    if not any(row.quantity for row in canteiro.installations.all()):
        missing.append("ao menos uma instalação com quantidade")
    if not canteiro.cmcc:
        missing.append("o CMCC (R$/m²) da UF")
    return missing


def factors(canteiro: Canteiro) -> dict:
    """Fatores da equação: contêiner (P/n × k2 × Cp) e terreno (FEAT × Cp)."""
    cp = Decimal(canteiro.cp)
    months = Decimal(canteiro.duration_months)
    return {
        "container": months / Decimal(canteiro.container_life_months) * canteiro.k2 * cp,
        "land": canteiro.feat * cp,
    }


def composition_rows(canteiro: Canteiro, cmcc_item: OwnItem) -> list[dict]:
    factor = factors(canteiro)
    containers: dict[str, dict] = {}
    for row in canteiro.installations.all():
        if not row.quantity:
            continue
        entry = containers.setdefault(row.container_code, {
            "input_group": "MA",
            "code": row.container_code,
            "description": row.container_description[:500],
            "unit": "un",
            "quantity": Decimal(0),
            "input_use": None,
            "proprietary_item": "",
        })
        entry["quantity"] += row.quantity
    rows = [containers[code] for code in sorted(containers)]
    for row in rows:
        row["quantity"] = (row["quantity"] * factor["container"]).quantize(QUANTITY)
    rows.append({
        "input_group": "MA",
        "code": cmcc_item.code,
        "description": cmcc_item.description[:500],
        "unit": "m²",
        "quantity": (Decimal(canteiro.land_area_m2) * factor["land"]).quantize(QUANTITY),
        "input_use": None,
        "proprietary_item": "",
    })
    return rows


def get_sicro_prices():
    """Porta dos preços SICRO dos contêineres (trocada nos testes)."""
    from quotations.api.views import get_sicro_prices as default

    return default()


def price_warnings(budget: Budget, rows: list[dict]) -> list[str]:
    """Contêineres sem preço no SICRO da UF e data-base do orçamento (e sem
    valor de insumo informado): a composição não calcula sem eles."""
    codes = [row["code"] for row in rows if not row["code"].startswith("P")]
    informed = set(budget.input_values.filter(code__in=codes).values_list("code", flat=True))
    codes = [code for code in codes if code not in informed]
    if not codes:
        return []
    when = f"{budget.source_file_uf.upper()} {month_year(budget.monetary_base_date)}"
    try:
        found = get_sicro_prices().prices(
            codes, uf=budget.source_file_uf.upper(), data_base=budget.monetary_base_date.isoformat()
        )
    except PricebookError as exc:
        return [f"Não foi possível conferir os preços dos contêineres no SICRO ({exc})."]
    missing = [row for row in rows if row["code"] in codes and row["code"] not in found]
    return [
        f"{row['code']} ({row['description']}) não tem preço no SICRO {when}: informe o valor em "
        "Preços › Valores de insumo (grupo MA, unidade un) para a composição calcular."
        for row in missing
    ]


def _new_item(budget: Budget, kind: str, description: str, unit: str, user_id) -> OwnItem:
    project = budget.project
    codes = OwnItem.objects.filter(own_domain.project_domain_q(project)).values_list("code", flat=True)
    return OwnItem.objects.create(
        kind=kind,
        code=own_domain.next_code(kind, list(codes)),
        description=description[:250],
        unit=unit,
        team_id=project.team_id,
        owner_user_id=project.owner_user_id,
        production=ONE,
        created_by_user_id=user_id,
        updated_by_user_id=user_id,
    )


def cmcc_description(budget: Budget) -> str:
    return f"Custo Médio da Construção Civil - CMCC ({budget.source_file_uf}) - terreno do canteiro"


def _add_to_plan(budget: Budget, service: BudgetService, messages: list[str]) -> None:
    if WorkPlanService.objects.filter(plan__budget=budget, service=service).exists():
        return
    plan, warning = _plan_for(budget)
    if plan is None:
        if budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
            messages.append(
                "O orçamento soma os planos de trabalho e não há plano independente: inclua o canteiro "
                "num plano para ele entrar no cálculo."
            )
        return
    WorkPlanService.objects.create(
        plan=plan,
        service=service,
        quantity_mode=WorkPlanService.QuantityMode.DIRECT,
        direct_quantity=ONE,
        quantity=ONE,
        inventory_unit=service.unit,
        justification="Canteiro de obras: uma vez no contrato.",
    )
    messages.append(f"Canteiro incluído no plano de trabalho {plan.name} com quantidade 1.")
    if warning:
        messages.append(warning.replace("a mobilização conta", "o canteiro conta"))


def create(budget: Budget, *, user_id=None) -> Created:
    canteiro = Canteiro.objects.get(budget=budget)
    missing = problems(canteiro)
    if missing:
        raise CanteiroCompositionError("Para criar a composição do canteiro, falta " + "; ".join(missing) + ".")

    messages: list[str] = []
    with transaction.atomic():
        record = (
            CanteiroComposition.objects.select_for_update(of=("self",)).filter(budget=budget)
            .select_related("main", "cmcc_item", "service").first()
        )
        created = record is None
        if created:
            record = CanteiroComposition(
                budget=budget,
                main=_new_item(budget, OwnItem.Kind.COMPOSITION, f"{DESCRIPTION} - orçamento {budget.pk}", "un", user_id),
            )
        cmcc_item = record.cmcc_item
        if cmcc_item is None:
            cmcc_item = _new_item(budget, OwnItem.Kind.MATERIAL, cmcc_description(budget), "m²", user_id)
            record.cmcc_item = cmcc_item
        OwnItemPrice.objects.update_or_create(
            project=budget.project,
            item=cmcc_item,
            defaults={
                "price_date": budget.monetary_base_date,
                "adjustment_index_id": None,
                "value": canteiro.cmcc,
                "source": canteiro.cmcc_source or "Informado na tela de instalação de canteiro.",
                "updated_by_user_id": user_id,
            },
        )

        main = record.main
        main.production = ONE
        main.updated_by_user_id = user_id
        main.save()
        rows = composition_rows(canteiro, cmcc_item)
        own_compositions.replace_items(main, rows)

        service = record.service
        if service is None or service.budget_id != budget.pk:
            in_budget = budget.compositions.filter(composition_id=main.code).select_related("service").first()
            service = in_budget.service if in_budget else BudgetService.objects.create(
                budget=budget, code=SERVICE_CODE, description=SERVICE_DESCRIPTION, unit="un", quantity=ONE,
            )
        record.service = service
        record.save()

        if not service.compositions.filter(composition_id=main.code).exists():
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
        _add_to_plan(budget, service, messages)
    plans.sync_budget_quantities(budget)
    messages.extend(price_warnings(budget, rows[:-1]))
    if not created:
        messages.insert(0, f"Composição {main.code} atualizada.")
    return Created(record, created, messages)
