"""Reajuste do preço cotado para a data-base (UC-08).

    preço reajustado = preço cotado × I(mês da data-base) / I(mês da cotação)

Os dois valores são da mesma série dos índices de reajustamento do DNIT
(pricebook-engine). O mês da base da série vale 100 mesmo sem valor
gravado. Sem um dos dois valores (mês antes da base, ainda não publicado
ou série descontinuada), não há reajuste: o motivo vem em "error".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

# Série padrão das cotações (decisão do usuário).
DEFAULT_INDEX_NAME = "IGP-DI"

HUNDRED = Decimal("100")
FACTOR = Decimal("0.000001")
PRICE = Decimal("0.0001")


@dataclass(frozen=True)
class IndexSeries:
    id: int
    name: str
    # Mês em que a série vale 100.
    base_date: date
    discontinued_after: date | None

    @property
    def label(self) -> str:
        return f"{self.name} ({self.base_date:%m/%Y} = 100)"


@dataclass(frozen=True)
class Adjustment:
    index_id: int
    index_name: str
    quotation_month: date
    target_month: date
    quotation_index: Decimal | None
    target_index: Decimal | None
    factor: Decimal | None
    adjusted_unit_price: Decimal | None
    error: str | None


class AdjustmentIndexPort:
    """Séries e valores dos índices de reajustamento."""

    def series(self) -> list[IndexSeries]:
        raise NotImplementedError

    def values(self, index_id: int, months: list[date]) -> dict[date, Decimal]:
        raise NotImplementedError


def first_of_month(value: date) -> date:
    return value.replace(day=1)


def default_series(series: list[IndexSeries]) -> IndexSeries | None:
    """IGP-DI em vigor (a de base mais recente, se houver mais de uma)."""
    candidates = [
        item for item in series
        if item.name == DEFAULT_INDEX_NAME and item.discontinued_after is None
    ]
    return max(candidates, key=lambda item: item.base_date, default=None)


def months_needed(quoted_at: date, target: date) -> list[date]:
    return sorted({first_of_month(quoted_at), first_of_month(target)})


def _missing(series: IndexSeries, month: date) -> str:
    label = f"{month:%m/%Y}"
    if month < series.base_date:
        return f"{series.name}: {label} é anterior à base da série ({series.base_date:%m/%Y})."
    if series.discontinued_after and month > series.discontinued_after:
        return (
            f"{series.name}: série descontinuada após "
            f"{series.discontinued_after:%m/%Y}; não há índice para {label}."
        )
    return f"{series.name}: índice de {label} ainda não publicado."


def adjust(
    unit_price: Decimal,
    quoted_at: date,
    target: date,
    series: IndexSeries,
    values: dict[date, Decimal],
) -> Adjustment:
    quotation_month = first_of_month(quoted_at)
    target_month = first_of_month(target)

    def value_of(month: date) -> Decimal | None:
        if month == series.base_date:
            return values.get(month, HUNDRED)
        return values.get(month)

    quotation_index = value_of(quotation_month)
    target_index = value_of(target_month)

    error = None
    if quotation_index is None:
        error = _missing(series, quotation_month)
    elif target_index is None:
        error = _missing(series, target_month)

    if error:
        return Adjustment(
            index_id=series.id, index_name=series.name,
            quotation_month=quotation_month, target_month=target_month,
            quotation_index=quotation_index, target_index=target_index,
            factor=None, adjusted_unit_price=None, error=error,
        )

    ratio = target_index / quotation_index
    return Adjustment(
        index_id=series.id, index_name=series.name,
        quotation_month=quotation_month, target_month=target_month,
        quotation_index=quotation_index, target_index=target_index,
        factor=ratio.quantize(FACTOR),
        adjusted_unit_price=(unit_price * ratio).quantize(PRICE),
        error=None,
    )
