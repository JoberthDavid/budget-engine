"""Administração local: dados do orçamento → cálculo → composição própria.

A composição (unidade un, produção 1) tem a mão de obra em meses e os
veículos e equipamentos em horas de todo o prazo. Os custos diversos (5%,
Manual 3.7) vão no campo FIC da composição: como só há mão de obra e
equipamentos, ele incide sobre a soma das demais parcelas (× 1,05).

Entra no orçamento como o canteiro: serviço novo (ADM, quantidade 1),
fator 1 e, havendo planos de trabalho, medição direta de 1 no primeiro
plano independente. Criar de novo só refaz as linhas.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from app.canteiro_composition import _new_item
from app.models import Budget, BudgetComposition, BudgetService, Canteiro
from app.month_year import month_year
from asphalt.application import transport_reference
from local_administration.domain import calculation as calc
from local_administration.domain import reference as ref
from local_administration.models import LocalAdministration, LocalAdministrationComposition
from mobilization.compositions import _default_bdi_id, _plan_for
from own_items import compositions as own_compositions
from own_items.models import OwnItem
from quotations.domain.sicro import PricebookError
from work_plans import application as plans
from work_plans.models import WorkPlanService

ONE = Decimal(1)
DESCRIPTION = "Administração local de conservação rodoviária"
SERVICE_CODE = "ADM"
SERVICE_DESCRIPTION = "Administração local"


class LocalAdministrationError(Exception):
    pass


@dataclass
class Created:
    record: LocalAdministrationComposition
    created: bool
    messages: list[str] = field(default_factory=list)


def get_codes_catalog():
    """Porta dos códigos com preço no SICRO (trocada nos testes)."""
    from local_administration.adapters.pricebook_codes import PricebookCodesAdapter

    return PricebookCodesAdapter()


def physical(budget: Budget) -> Canteiro:
    """Extensão e prazo: as mesmas regras (e a extensão manual) do canteiro."""
    return Canteiro.objects.filter(budget=budget).first() or Canteiro(budget=budget)


def lane_km(administration: LocalAdministration, site: Canteiro) -> Decimal | None:
    length = site.segment_length_km
    return calc.lane_km(
        None if length is None else Decimal(length),
        Decimal(administration.dual_carriageway_km),
        Decimal(administration.third_lane_km),
        administration.manual_lane_km,
    )


def workers(administration: LocalAdministration) -> tuple[Decimal | None, str]:
    if administration.workers_source == LocalAdministration.WorkersSource.MANUAL:
        return administration.manual_workers, administration.workers_basis
    # A estimativa é sempre média mensal.
    return administration.estimated_workers, calc.MEAN


def can_create(administration: LocalAdministration, site: Canteiro) -> bool:
    """Nada falta, a não ser a estimativa, que a criação faz sozinha."""
    pending = (
        administration.workers_source == LocalAdministration.WorkersSource.ESTIMATE
        and administration.estimated_workers is None
    )
    return not calculate(administration, site, assumed_workers=Decimal(0) if pending else None).missing


def calculate(
    administration: LocalAdministration, site: Canteiro | None = None, *, assumed_workers: Decimal | None = None
) -> calc.Result:
    site = site or physical(administration.budget)
    quantity, basis = workers(administration)
    if quantity is None:
        quantity = assumed_workers
    return calc.calculate(calc.Inputs(
        months=site.duration_months,
        lane_km=lane_km(administration, site),
        workers=quantity,
        workers_basis=basis,
        adjustments={
            row.key: calc.Adjustment(row.quantity, row.substitute_code, row.justification)
            for row in administration.adjustments.all()
        },
        extras=tuple(
            calc.Extra(row.code, row.quantity, row.justification) for row in administration.extras.all()
        ),
        controls=tuple(
            calc.Control(row.family, row.service.quantity, row.conversion_factor, row.hourly_production)
            for row in administration.controls.select_related("service")
        ),
    ))


def available_codes(budget: Budget, codes) -> set[str]:
    """Códigos com preço no SICRO da UF e data-base ou com valor informado.

    Fora do SICRO, o valor informado só calcula com unidade e, no
    equipamento, com os custos produtivo (PR) e improdutivo (IM)."""
    values: dict[str, set[str]] = {}
    for row in budget.input_values.filter(code__in=codes).exclude(unit=""):
        values.setdefault(row.code, set()).add(row.classification)
    informed = {code for code, found in values.items() if code.startswith("P") or {"PR", "IM"} <= found}
    rest = [code for code in codes if code not in informed]
    if not rest:
        return informed
    return informed | get_codes_catalog().available(
        rest,
        uf=budget.source_file_uf,
        data_base=budget.monetary_base_date.isoformat(),
        type_system=budget.type_system,
    )


def _calculation_request(budget: Budget):
    """O orçamento sem a própria administração local, para a estimativa."""
    from app.api.abc_views import _load_budget, budget_calculation_request

    request = budget_calculation_request(_load_budget(budget.pk))
    record = LocalAdministrationComposition.objects.filter(budget=budget).select_related("main").first()
    own = record.main.code if record else None
    services = tuple(
        replace(service, compositions=tuple(row for row in service.compositions if row.composition_id != own))
        for service in request.services
        # Quantidade zero não gera horas; composição com problema não impede a estimativa.
        if service.quantity
    )
    return replace(request, services=tuple(service for service in services if service.compositions))


def estimate_workers(administration: LocalAdministration) -> Decimal:
    """Mão de obra ordinária média pelas horas das composições do orçamento.

    Subestima: os operadores estão no custo horário dos equipamentos."""
    from app.api.abc_views import get_composition_inputs, get_composition_inputs_cache
    from app.application.abc_inputs import value_compositions

    budget = administration.budget
    months = physical(budget).duration_months
    if not months:
        raise LocalAdministrationError(
            "Para estimar a mão de obra, falta o prazo da obra: configure o cronograma do orçamento."
        )
    request = _calculation_request(budget)
    valued, issues, _ = value_compositions(request, get_composition_inputs(), get_composition_inputs_cache())
    if issues:
        codes = ", ".join(sorted({str(issue.entity_id) for issue in issues})[:5])
        raise LocalAdministrationError(
            f"Não foi possível estimar a mão de obra: composições que não calculam ({codes}). "
            "Corrija-as ou digite a mão de obra."
        )
    hours = month_units = Decimal(0)
    for service in request.services:
        for item in service.compositions:
            amount = service.quantity * item.factor
            for row in valued[(item.composition_id, item.reference_base_date)].inputs:
                if row.group != "MO":
                    continue
                if (row.unit or "").strip().lower() in ("mês", "mes"):
                    month_units += row.quantity * amount
                else:
                    hours += row.quantity * amount
    administration.estimated_workers = calc.mean_workers(hours, month_units, months).quantize(Decimal("0.0001"))
    administration.estimated_at = timezone.now()
    administration.save(update_fields=["estimated_workers", "estimated_at", "updated_at"])
    return administration.estimated_workers


def outdated(record: LocalAdministrationComposition | None, result: calc.Result) -> bool:
    """A composição gravada não corresponde mais ao cálculo atual."""
    if record is None or result.missing:
        return False
    saved = sorted(
        (item.input_group, item.code, item.quantity, item.input_use or Decimal(0))
        for item in record.main.composition_items.all()
    )
    current = sorted(
        (row["input_group"], row["code"], row["quantity"], row["input_use"] or Decimal(0))
        for row in calc.composition_rows(result)
    )
    return saved != current


def price_warnings(budget: Budget, rows: list[dict]) -> list[str]:
    codes = [row["code"] for row in rows]
    try:
        found = available_codes(budget, codes)
    except PricebookError as exc:
        return [f"Não foi possível conferir os preços no SICRO ({exc})."]
    when = f"{budget.source_file_uf.upper()} {month_year(budget.monetary_base_date)}"
    return [
        f"{row['code']} ({row['description']}) não tem preço no SICRO {when}: troque pelo equivalente na tela "
        "ou informe o valor em Preços › Valores de insumo para a composição calcular."
        for row in rows
        if row["code"] not in found
    ]


def _add_to_plan(budget: Budget, service: BudgetService, messages: list[str]) -> None:
    if WorkPlanService.objects.filter(plan__budget=budget, service=service).exists():
        return
    plan, warning = _plan_for(budget)
    if plan is None:
        if budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
            messages.append(
                "O orçamento soma os planos de trabalho e não há plano independente: inclua a administração "
                "local num plano para ela entrar no cálculo."
            )
        return
    WorkPlanService.objects.create(
        plan=plan,
        service=service,
        quantity_mode=WorkPlanService.QuantityMode.DIRECT,
        direct_quantity=ONE,
        quantity=ONE,
        inventory_unit=service.unit,
        justification="Administração local: uma vez no contrato, com todo o prazo.",
    )
    messages.append(f"Administração local incluída no plano de trabalho {plan.name} com quantidade 1.")
    if warning:
        messages.append(warning.replace("a mobilização conta", "a administração local conta"))


def create(budget: Budget, *, user_id=None) -> Created:
    administration, _ = LocalAdministration.objects.get_or_create(budget=budget)
    administration.budget = budget
    result = calculate(administration)
    if result.missing:
        raise LocalAdministrationError(
            "Para criar a composição da administração local, falta " + "; ".join(result.missing) + "."
        )
    rows = calc.composition_rows(result)
    if not rows:
        raise LocalAdministrationError("Todas as quantidades da administração local estão zeradas.")

    messages: list[str] = []
    with transaction.atomic():
        record = (
            LocalAdministrationComposition.objects.select_for_update(of=("self",)).filter(budget=budget)
            .select_related("main", "service").first()
        )
        created = record is None
        if created:
            record = LocalAdministrationComposition(
                budget=budget,
                main=_new_item(
                    budget, OwnItem.Kind.COMPOSITION, f"{DESCRIPTION} - orçamento {budget.pk}", "un", user_id
                ),
            )
        main = record.main
        main.production = ONE
        main.fic = ref.MISCELLANEOUS
        main.updated_by_user_id = user_id
        main.save()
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
    messages.extend(price_warnings(budget, rows))
    if not created:
        messages.insert(0, f"Composição {main.code} atualizada.")
    return Created(record, created, messages)
