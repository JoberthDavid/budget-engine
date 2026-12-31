"""Dados do relatório: o cálculo do orçamento, as composições usadas (as
principais e, descendo pelas referências, todas as auxiliares) e as telas
de cálculo pedidas.

Cada seção é montada pelas mesmas funções que respondem às telas, para que
o relatório mostre os mesmos números. Uma seção que falha não derruba o
relatório: vira um aviso e a aba sai com a mensagem.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Callable

from django.db.models import Q

from app.models import Budget
from app.month_year import month_year

# Ordem das abas. "summary" e "spreadsheet" saem sempre.
SECTIONS = (
    "summary",
    "spreadsheet",
    "compositions",
    "bdi",
    "abc_services",
    "abc_inputs",
    "inputs",
    "schedule",
    "mobilization",
    "canteiro",
    "local_administration",
    "asphalt",
    "transports",
    "fit",
    "ner",
)
ALWAYS = ("summary", "spreadsheet")
SECTION_LABELS = {
    "summary": "Resumo",
    "spreadsheet": "Orçamento",
    "compositions": "Composições (principais e auxiliares)",
    "bdi": "BDI",
    "abc_services": "Curva ABC das composições",
    "abc_inputs": "Curva ABC dos insumos",
    "inputs": "Custo dos insumos (mão de obra, materiais e equipamentos)",
    "schedule": "Cronograma físico-financeiro",
    "mobilization": "Mobilização e desmobilização",
    "canteiro": "Instalação de canteiro (mapa e áreas)",
    "local_administration": "Administração local",
    "asphalt": "Materiais asfálticos (com o mapa)",
    "transports": "Transportes",
    "fit": "FIT",
    "ner": "NER — memória de cálculo (mapa e tabelas)",
}

# Limite de composições abertas (principais + auxiliares) num relatório.
COMPOSITION_LIMIT = 400

# Grupos das linhas de composição referenciada no composition-engine.
REFERENCE_GROUPS = {
    "AX": "Atividades auxiliares",
    "TF": "Tempo fixo",
    "LN": "Transporte (rodovia não pavimentada)",
    "RP": "Transporte (revestimento primário)",
    "PV": "Transporte (rodovia pavimentada)",
    "FO": "Transporte (ferrovia)",
}

Progress = Callable[[str], None]


def normalize_sections(raw) -> list[str]:
    """Seções pedidas, na ordem das abas; sem pedido, todas."""
    asked = set(raw or SECTIONS)
    unknown = sorted(asked - set(SECTIONS))
    if unknown:
        raise ValueError(f"Seções desconhecidas: {', '.join(unknown)}.")
    return [name for name in SECTIONS if name in asked or name in ALWAYS]


def number(value):
    """Texto numérico da API em Decimal; o resto como veio."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return Decimal(str(value))
    if isinstance(value, str) and value.strip():
        try:
            return Decimal(value)
        except InvalidOperation:
            return value
    return value


@dataclass
class CompositionSheet:
    """Uma composição aberta no relatório."""

    code: str
    reference_base_date: str
    fit_percentage: Decimal
    principal: bool
    description: str = ""
    unit: str = ""
    # Serviços do orçamento que usam a composição (principal).
    services: list[str] = field(default_factory=list)
    # Composições que a referenciam (auxiliar), "código (data)".
    parents: list[str] = field(default_factory=list)
    transport_unit_cost: Decimal | None = None
    result: dict | None = None
    error: str = ""

    @property
    def key(self) -> tuple[str, str, Decimal]:
        return self.code, self.reference_base_date, self.fit_percentage


@dataclass
class ReportData:
    budget: Budget
    sections: list[str]
    calculation: dict | None = None
    calculation_error: str = ""
    compositions: list[CompositionSheet] = field(default_factory=list)
    compositions_truncated: bool = False
    screens: dict[str, dict] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)


def get_detail_calculator():
    """Porta da marcha de cálculo da composição (trocada nos testes)."""
    from app.adapters.composition_engine import CompositionEngineAdapter

    return CompositionEngineAdapter()


def get_description_source():
    """Descrições do SICRO no pricebook (trocada nos testes)."""
    from input_values.structures import get_composition_source

    return get_composition_source()


def _error_text(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    return text[:500]


# ---------------------------------------------------------------- cálculo


def calculation_request(budget: Budget):
    from app.api.abc_views import budget_calculation_request

    return budget_calculation_request(budget)


def calculate(budget: Budget, request) -> dict:
    """Mesmo cálculo da tela do orçamento (POST budgets/calculate com o
    orçamento gravado); finalizado devolve o resultado guardado."""
    from app.api.views import calculation_response_data, get_calculate_budget
    from app.domain.models import ValidationIssue

    if budget.status == Budget.Status.FINALIZED:
        from input_values.finalization import stored

        finalized = stored(budget)
        if finalized is not None and finalized.result:
            return dict(finalized.result)

    from own_items.pricing import budget_engine_values

    own_issues = [
        ValidationIssue(code="OWN_ITEM_PRICE", severity="WARNING", entity="OwnItem", entity_id=code, message=message)
        for code, message in budget_engine_values(budget).issues
    ]
    calculation_id, calculated, issues = get_calculate_budget().execute(request)
    return dict(calculation_response_data(calculation_id, calculated, [*own_issues, *issues]))


# ------------------------------------------------------------ composições


def principal_compositions(calculation: dict) -> list[CompositionSheet]:
    """Composições do resultado do cálculo, sem repetir (código, data-base
    e FIT), com os serviços que as usam."""
    found: dict[tuple, CompositionSheet] = {}
    for service in (calculation.get("budget") or {}).get("services") or []:
        label = " ".join(str(part) for part in (service.get("code"), service.get("description")) if part)
        for item in service.get("compositions") or []:
            fit = number(item.get("fit_percentage")) or Decimal("0")
            sheet = CompositionSheet(
                code=str(item["composition_id"]),
                reference_base_date=str(item["reference_base_date"]),
                fit_percentage=Decimal(fit),
                principal=True,
            )
            sheet = found.setdefault(sheet.key, sheet)
            if label and label not in sheet.services:
                sheet.services.append(label)
            transport = number(item.get("transport_unit_cost"))
            if isinstance(transport, Decimal) and transport:
                sheet.transport_unit_cost = transport
    return list(found.values())


def collect_compositions(
    budget: Budget,
    request,
    calculation: dict,
    *,
    calculator=None,
    progress: Progress | None = None,
    limit: int = COMPOSITION_LIMIT,
) -> tuple[list[CompositionSheet], bool]:
    """Abre as principais e desce pelas composições referenciadas (AX, TF e
    transportes), em largura: cada auxiliar sai uma vez, com quem a usa.
    As auxiliares são calculadas na data-base da composição que as usa, sem
    FIT (o FIT é da principal), como no composition-engine."""
    calculator = calculator or get_detail_calculator()
    sheets: dict[tuple, CompositionSheet] = {}
    queue: deque[CompositionSheet] = deque()
    for sheet in principal_compositions(calculation):
        sheets[sheet.key] = sheet
        queue.append(sheet)

    truncated = False
    opened = 0
    while queue:
        sheet = queue.popleft()
        if opened >= limit:
            truncated = True
            break
        opened += 1
        if progress:
            progress(f"Composições: {opened} de {len(sheets)}")
        try:
            sheet.result = calculator.calculate_detail(
                source_file_uf=request.source_file_uf,
                methodology=request.methodology,
                type_system=request.type_system,
                monetary_base_date=request.monetary_base_date,
                composition_id=sheet.code,
                reference_base_date=sheet.reference_base_date,
                fit_percentage=sheet.fit_percentage,
                input_values=request.input_values,
                compositions=request.structures_for(sheet.reference_base_date),
            )
        except Exception as exc:  # noqa: BLE001 - a composição sai com o erro
            sheet.error = _error_text(exc)
            continue

        parent = f"{sheet.code} ({sheet.reference_base_date})"
        for line in (sheet.result.get("detail") or {}).get("composition_references") or []:
            child = CompositionSheet(
                code=str(line.get("code")),
                reference_base_date=sheet.reference_base_date,
                fit_percentage=Decimal("0"),
                principal=False,
                description=str(line.get("description") or ""),
                unit=str(line.get("unit") or ""),
            )
            existing = sheets.get(child.key)
            if existing is None:
                sheets[child.key] = existing = child
                queue.append(child)
            if parent not in existing.parents:
                existing.parents.append(parent)
            if not existing.description and line.get("description"):
                existing.description = str(line["description"])
            if not existing.unit and line.get("unit"):
                existing.unit = str(line["unit"])

    collected = [sheet for sheet in sheets.values() if sheet.result is not None or sheet.error]
    _describe(budget, collected)
    return collected, truncated


def _describe(budget: Budget, sheets: list[CompositionSheet]) -> None:
    """Descrição e unidade: estrutura do orçamento, composição própria,
    linha da composição que a usa e, por fim, o SICRO no pricebook."""
    from own_items.compositions import budget_compositions

    structures = {
        (row.code, row.reference_base_date.isoformat()): row
        for row in budget.composition_structures.all()
    }
    own = {item.code: item for item in budget_compositions(budget)}
    for sheet in sheets:
        structure = structures.get((sheet.code, sheet.reference_base_date))
        item = own.get(sheet.code)
        if structure is not None and structure.description:
            sheet.description = structure.description
            sheet.unit = structure.unit or sheet.unit
        elif item is not None:
            sheet.description = item.description
            sheet.unit = item.unit or sheet.unit

    missing: dict[str, list[CompositionSheet]] = {}
    for sheet in sheets:
        if not sheet.description or not sheet.unit:
            missing.setdefault(sheet.reference_base_date, []).append(sheet)
    if not missing:
        return
    try:
        source = get_description_source()
        for data_base, group in missing.items():
            rows = source.structures([sheet.code for sheet in group], data_base)
            for sheet in group:
                row = rows.get(sheet.code) or {}
                sheet.description = sheet.description or str(row.get("generic_description") or "")
                sheet.unit = sheet.unit or str(row.get("unit") or "")
    except Exception:  # noqa: BLE001 - sem pricebook, fica sem descrição
        return


# ------------------------------------------------------------------ telas


def _bdi(budget: Budget) -> dict:
    from bdi.services.bdi_calculation import calculate_bdi

    links = budget.budget_bdis.select_related("bdi").order_by("pk")
    return {
        "bdis": [
            {
                "id": link.pk,
                "name": link.bdi.name,
                **calculate_bdi(link.bdi.quotas.all()).as_dict(),
            }
            for link in links
        ]
    }


def _abc_services(budget: Budget, calculation: dict, request) -> dict:
    from app.api.abc_views import _curve_data, _decimals_as_strings
    from app.api.views import get_calculate_budget
    from app.application.abc_curve import DEFAULT_A_LIMIT, DEFAULT_B_LIMIT, build_composition_curve

    _, calculated, issues = get_calculate_budget().execute(request)
    if calculated is None:
        raise RuntimeError("Orçamento sem cálculo: " + "; ".join(issue.message for issue in issues))
    curve = build_composition_curve(calculated, a_limit=DEFAULT_A_LIMIT, b_limit=DEFAULT_B_LIMIT)
    return _decimals_as_strings(_curve_data(curve))


def _abc_inputs(budget: Budget, request) -> dict:
    from app.api.abc_views import (
        _decimals_as_strings,
        _inputs_data,
        get_composition_inputs,
        get_composition_inputs_cache,
    )
    from app.application.abc_curve import DEFAULT_A_LIMIT, DEFAULT_B_LIMIT
    from app.application.abc_inputs import GROUPS, build_input_curves, value_compositions

    valued, issues, _ = value_compositions(request, get_composition_inputs(), get_composition_inputs_cache())
    if issues:
        raise RuntimeError("; ".join(issue.message for issue in issues))
    result = build_input_curves(request, valued, a_limit=DEFAULT_A_LIMIT, b_limit=DEFAULT_B_LIMIT)
    return _decimals_as_strings(_inputs_data(result, GROUPS))


def _input_origins(budget: Budget, codes: set[str]) -> dict[str, dict]:
    """Origem do valor de cada insumo no orçamento; o que não está aqui é do SICRO.

    Ordem de precedência igual à do cálculo: substituição (cotação ou ANP),
    valor do orçamento (informado ou cotação) e item próprio.
    """
    from input_values.models import BudgetInputSubstitution, BudgetInputValue
    from own_items.models import OwnItem

    origins: dict[str, dict] = {}
    own = OwnItem.objects.filter(code__in=codes).exclude(kind=OwnItem.Kind.COMPOSITION)
    for code in own.values_list("code", flat=True):
        origins[code] = {"origin": "Próprio", "published": ""}
    for value in budget.input_values.filter(code__in=codes).exclude(source=BudgetInputValue.Source.FINALIZATION):
        origins[value.code] = {"origin": value.get_source_display(), "published": ""}
    # A linha do insumo pode vir com o código do substituto ou com o do SICRO.
    for item in budget.input_substitutions.filter(Q(code__in=codes) | Q(sicro_code__in=codes)):
        asphalt = item.source == BudgetInputSubstitution.Source.ASPHALT
        origin = {
            "origin": "ANP" if asphalt else "Cotação",
            "published": month_year(item.quoted_at),
        }
        for code in (item.code, item.sicro_code):
            if code in codes:
                origins[code] = origin
    return origins


def _inputs(budget: Budget, request, curve: dict | None) -> dict:
    """Custo de cada insumo das composições do orçamento (mão de obra,
    materiais e equipamentos), com a origem do valor."""
    curve = curve or _abc_inputs(budget, request)
    codes = {item["code"] for group in curve.get("groups") or [] for item in group.get("items") or []}
    return {"groups": curve.get("groups") or [], "origins": _input_origins(budget, codes)}


def _schedule(budget: Budget) -> dict:
    from app.api.schedule_views import _schedule_response

    return dict(_schedule_response(budget).data)


def _mobilization(budget: Budget) -> dict:
    from mobilization.api.views import _report_response

    return dict(_report_response(budget).data)


def _asphalt(budget: Budget) -> dict:
    from app.api.abc_views import _decimals_as_strings
    from app.api.site_views import site_map_data
    from asphalt.api.views import _response

    return _decimals_as_strings({**dict(_response(budget).data), "site_map": site_map_data(budget)})


def _canteiro(budget: Budget) -> dict:
    """Canteiro gravado (parâmetros, áreas e instalações) e o mapa do canteiro."""
    from app.api.abc_views import _decimals_as_strings
    from app.api.canteiro_views import _payload
    from app.api.site_views import site_map_data
    from app.models import Canteiro

    canteiro = Canteiro.objects.filter(budget=budget).select_related("budget").first()
    payload = None
    if canteiro is not None:
        payload = {**_payload(canteiro), "nature_label": canteiro.get_nature_display()}
    return _decimals_as_strings({"canteiro": payload, "site_map": site_map_data(budget)})


def _local_administration(budget: Budget) -> dict:
    from app.api.abc_views import _decimals_as_strings
    from local_administration.api.views import payload
    from local_administration.models import LocalAdministration

    administration = LocalAdministration.objects.filter(budget=budget).select_related("budget").first()
    return _decimals_as_strings({"administration": payload(administration) if administration else None})


def _transports(budget: Budget) -> dict:
    from transports.api.views import _report_response

    response, _, _ = _report_response(budget)
    return dict(response.data)


def _fit(budget: Budget) -> dict:
    from app.api.abc_views import _decimals_as_strings
    from fit.api.views import _data

    return _decimals_as_strings(_data(budget))


def _ner(budget: Budget) -> dict:
    """Cálculo do NER vinculado ao orçamento e as medições dos planos de
    trabalho que usam o NER como nível de esforço."""
    from app.api.abc_views import _decimals_as_strings
    from ner.api.budget_ner import _response
    from ner.models import BudgetMowingWorkload
    from work_plans.models import WorkPlanService

    workload = BudgetMowingWorkload.objects.filter(budget=budget).first()
    data = dict(_response(budget, workload).data)
    calculation = data.get("calculation")
    items = (
        WorkPlanService.objects.filter(
            plan__budget=budget,
            quantity_mode=WorkPlanService.QuantityMode.INVENTORY_X_EFFORT,
            effort_source=WorkPlanService.EffortSource.NER,
        )
        .select_related("plan", "service")
        .order_by("plan__start_date", "plan_id", "service__code", "service_id")
    )
    usages = [
        {
            "plan": item.plan.name,
            "service_code": item.service.code,
            "service_description": item.service.description,
            "inventory_quantity": item.inventory_quantity,
            "inventory_unit": item.inventory_unit,
            "effort_unit": item.effort_unit,
            "quantity": item.quantity,
            "unit": item.service.unit,
        }
        for item in items
    ]
    return _decimals_as_strings(
        {"calculation": dict(calculation) if calculation else None, "usages": usages}
    )


def collect(budget: Budget, sections: list[str], *, progress: Progress | None = None) -> ReportData:
    progress = progress or (lambda text: None)
    data = ReportData(budget=budget, sections=sections)

    progress("Calculando o orçamento")
    request = calculation_request(budget)
    try:
        data.calculation = calculate(budget, request)
    except Exception as exc:  # noqa: BLE001
        data.calculation_error = _error_text(exc)
        data.messages.append(f"O orçamento não foi calculado: {data.calculation_error}")

    if "compositions" in sections and data.calculation is not None:
        progress("Composições")
        try:
            data.compositions, data.compositions_truncated = collect_compositions(
                budget, request, data.calculation, progress=progress
            )
        except Exception as exc:  # noqa: BLE001
            data.errors["compositions"] = _error_text(exc)
        if data.compositions_truncated:
            data.messages.append(
                f"O relatório abre até {COMPOSITION_LIMIT} composições; as demais ficaram de fora."
            )
        failed = [sheet.code for sheet in data.compositions if sheet.error]
        if failed:
            data.messages.append(f"Composições que não calcularam: {', '.join(failed[:20])}.")

    builders = {
        "bdi": lambda: _bdi(budget),
        "abc_services": lambda: _abc_services(budget, data.calculation, request),
        "abc_inputs": lambda: _abc_inputs(budget, request),
        "inputs": lambda: _inputs(budget, request, data.screens.get("abc_inputs")),
        "schedule": lambda: _schedule(budget),
        "mobilization": lambda: _mobilization(budget),
        "canteiro": lambda: _canteiro(budget),
        "local_administration": lambda: _local_administration(budget),
        "asphalt": lambda: _asphalt(budget),
        "transports": lambda: _transports(budget),
        "fit": lambda: _fit(budget),
        "ner": lambda: _ner(budget),
    }
    for name in sections:
        builder = builders.get(name)
        if builder is None:
            continue
        progress(SECTION_LABELS[name])
        try:
            data.screens[name] = builder()
        except Exception as exc:  # noqa: BLE001 - a aba sai com o erro
            data.errors[name] = _error_text(exc)
            data.messages.append(f"{SECTION_LABELS[name]}: {data.errors[name]}")
    return data
