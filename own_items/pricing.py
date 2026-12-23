"""Valores de insumo que o orçamento manda ao composition-engine.

Junta os itens próprios com preço no projeto (UC-19), reajustados até a
data-base do orçamento, e os valores de insumo do orçamento (13, passo 1),
que valem por cima de tudo, inclusive dos itens próprios.

Reajuste: preço × I(data-base) / I(data do preço), na série do preço
(IGP-DI se nenhuma). Sem índice para algum dos meses, o preço vai sem
reajuste e o motivo volta como aviso. Item próprio usado numa estrutura
do orçamento sem preço no projeto também vira aviso: não se inventa valor.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from app.domain.models import InputValueInput
from own_items.domain import project_domain_q
from own_items.models import OwnItem, OwnItemPrice
from quotations.domain.adjustment import adjust, default_series, first_of_month, months_needed
from quotations.domain.sicro import PricebookError

PLACES = Decimal("0.0001")


def get_index_port():
    """Séries e valores dos índices (trocada nos testes)."""
    from quotations.adapters.pricebook_prices import PricebookAdjustmentIndexAdapter

    return PricebookAdjustmentIndexAdapter()


@dataclass(frozen=True)
class OwnAdjustment:
    factor: Decimal
    index_name: str | None
    error: str | None


@dataclass
class EngineValues:
    values: tuple[InputValueInput, ...] = ()
    # (código, mensagem)
    issues: list[tuple[str, str]] = field(default_factory=list)
    own_codes: frozenset[str] = frozenset()
    adjustments: dict[int, OwnAdjustment] = field(default_factory=dict)


class _Adjuster:
    """Fator de reajuste de cada preço até a data-base, com as séries e os
    valores pedidos ao pricebook-engine uma vez só."""

    def __init__(self, target: date, port=None):
        self.target = target
        self.port = port
        self._series = None
        self._values: dict[int, dict] = {}

    def factor(self, price: OwnItemPrice) -> OwnAdjustment:
        if first_of_month(price.price_date) == first_of_month(self.target):
            return OwnAdjustment(Decimal(1), None, None)
        try:
            self.port = self.port or get_index_port()
            if self._series is None:
                self._series = self.port.series()
            series = (
                next((item for item in self._series if item.id == price.adjustment_index_id), None)
                if price.adjustment_index_id
                else default_series(self._series)
            )
            if series is None:
                return OwnAdjustment(Decimal(1), None, "série de reajuste não encontrada; preço sem reajuste")
            months = months_needed(price.price_date, self.target)
            known = self._values.setdefault(series.id, {})
            missing = [month for month in months if month not in known]
            if missing:
                known.update(self.port.values(series.id, missing))
        except PricebookError as exc:
            return OwnAdjustment(Decimal(1), None, f"{exc} Preço sem reajuste.")
        result = adjust(Decimal(1), price.price_date, self.target, series, known)
        if result.factor is None:
            return OwnAdjustment(Decimal(1), series.name, f"{result.error} Preço sem reajuste.")
        return OwnAdjustment(result.factor, series.name, None)


def _scaled(value: Decimal | None, factor: Decimal) -> Decimal | None:
    return None if value is None else (value * factor).quantize(PLACES)


def project_items(project):
    return OwnItem.objects.filter(project_domain_q(project))


def budget_engine_values(budget, port=None) -> EngineValues:
    """Valores de insumo do orçamento para o cálculo (próprios + 13.1)."""
    result = EngineValues()
    own: dict[tuple[str, str | None], InputValueInput] = {}

    items = list(project_items(budget.project))
    by_code = {item.code: item for item in items}
    result.own_codes = frozenset(by_code)
    prices = (
        OwnItemPrice.objects.filter(project=budget.project, item__in=items).select_related("item")
        if items
        else []
    )
    adjuster = _Adjuster(budget.monetary_base_date, port)
    priced = set()
    for price in prices:
        item = price.item
        adjustment = adjuster.factor(price)
        result.adjustments[price.pk] = adjustment
        if adjustment.error:
            result.issues.append((item.code, f"{item.code}: {adjustment.error}"))
        pairs = (
            [("PR", price.productive_value), ("IM", price.unproductive_value)]
            if item.kind == OwnItem.Kind.EQUIPMENT
            else [(None, price.value)]
        )
        for classification, value in pairs:
            if value is None:
                continue
            own[(item.code, classification)] = InputValueInput(
                code=item.code,
                value=_scaled(value, adjustment.factor),
                classification=classification,
                own=True,
                group=item.kind,
                unit=item.unit,
            )
            priced.add(item.code)

    # 13.1 por cima: o valor do orçamento vale, com os dados do item próprio.
    sicro: list[InputValueInput] = []
    for value in budget.input_values.all():
        classification = value.classification or None
        keys = [key for key in own if key[0] == value.code and (classification is None or key[1] == classification)]
        if keys:
            for key in keys:
                own[key] = replace(own[key], value=value.value)
        elif value.code in by_code:
            item = by_code[value.code]
            own[(value.code, classification)] = InputValueInput(
                code=value.code, value=value.value, classification=classification,
                own=True, group=item.kind, unit=item.unit,
            )
            priced.add(value.code)
        else:
            # Grupo e unidade: sem preço no SICRO da UF/data-base (material fora
            # da tabela), o composition-engine usa o valor com eles.
            sicro.append(InputValueInput(
                code=value.code, value=value.value, classification=classification,
                group=value.group or None, unit=value.unit or None,
            ))

    # Frete dos materiais asfálticos (Portaria DNIT 1977/2017): insumo das
    # composições de transporte da tela, com o preço recalculado agora.
    from asphalt.application import forget_report, freight_values

    forget_report(budget)
    freights, freight_issues = freight_values(budget)
    result.issues.extend(freight_issues)
    for code, value in freights.items():
        item = by_code.get(code)
        if item is None:
            continue
        own[(code, None)] = InputValueInput(code=code, value=value, own=True, group=item.kind, unit=item.unit)
        priced.add(code)
    priced |= {code for code, _ in freight_issues}

    # Itens próprios usados nas estruturas do orçamento e sem preço.
    from input_values.models import BudgetCompositionStructureItem

    used = set(
        BudgetCompositionStructureItem.objects.filter(
            structure__budget=budget, code__in=list(by_code)
        ).values_list("code", flat=True)
    )
    # Composições próprias que o orçamento usa (passo 2): os insumos delas.
    from own_items.compositions import budget_compositions, is_complete

    for composition in budget_compositions(budget):
        if not is_complete(composition):
            result.issues.append(
                (composition.code, f"{composition.code}: composição própria sem produção; complete a estrutura.")
            )
        used |= {
            row.code
            for row in composition.composition_items.all()
            if row.code in by_code and by_code[row.code].kind != OwnItem.Kind.COMPOSITION
        }
    for code in sorted(used - priced):
        result.issues.append((code, f"{code}: item próprio sem preço no projeto."))

    # Cotações por cima de tudo: o item do SICRO trocado pelo insumo novo.
    from input_values.substitutions import engine_values, priced_substitutions, substituted_codes

    rows = priced_substitutions(budget, result.issues)
    forget_report(budget)
    replaced = substituted_codes(rows)
    result.values = (
        tuple(item for item in sicro if item.code not in replaced)
        + tuple(item for key, item in own.items() if key[0] not in replaced)
        + tuple(engine_values(rows))
    )
    return result
