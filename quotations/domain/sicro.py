"""Preço SICRO de um material e a comparação com uma cotação (UC-08).

A comparação é preço reajustado para a data-base − preço SICRO, na
unidade do SICRO (o reajuste está em adjustment.py). O preço cotado vai
para a unidade do SICRO pelo fator de conversão de unidades da cotação
(preço × fator). Unidades diferentes sem fator: não comparável.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

CENTS = Decimal("0.01")
PRICE = Decimal("0.0001")
PERCENT = Decimal("0.01")


class PricebookError(Exception):
    """O pricebook-engine não respondeu ou respondeu fora do contrato."""


@dataclass(frozen=True)
class SicroPrice:
    code: str
    description: str
    unit: str
    unit_price: Decimal
    uf: str
    data_base: str


@dataclass(frozen=True)
class SicroComparison:
    price: SicroPrice
    comparable: bool
    # Cotado − SICRO; nulos quando as unidades diferem.
    difference: Decimal | None
    difference_percent: Decimal | None


class SicroPricePort:
    """Preços SICRO de materiais (grupo MA)."""

    def prices(self, codes: list[str], *, uf: str, data_base: str) -> dict[str, SicroPrice]:
        raise NotImplementedError

    def latest(self, code: str) -> SicroPrice | None:
        """O material na data-base mais recente, de qualquer UF."""
        raise NotImplementedError


_UNIT_ALIASES = {"m3": "m³", "m2": "m²", "dm3": "dm³", "cm3": "cm³"}


def normalize_unit(unit: str) -> str:
    value = (unit or "").strip().lower()
    return _UNIT_ALIASES.get(value, value)


def convert(unit_price: Decimal, factor: Decimal | None) -> Decimal:
    """Preço na unidade do sistema de referência (SICRO): preço × fator."""
    return unit_price if factor is None else unit_price * factor


def compare(
    unit_price: Decimal | None,
    unit: str,
    price: SicroPrice,
    *,
    converted: bool = False,
) -> SicroComparison:
    """unit_price: o preço já convertido e reajustado; None sem reajuste.

    converted: a cotação tem fator de conversão, logo o preço já está na
    unidade do SICRO, qualquer que seja a unidade cotada.
    """
    same_unit = converted or normalize_unit(unit) == normalize_unit(price.unit)
    if not same_unit or price.unit_price <= 0:
        return SicroComparison(price=price, comparable=False, difference=None, difference_percent=None)
    if unit_price is None:
        return SicroComparison(price=price, comparable=True, difference=None, difference_percent=None)

    difference = unit_price - price.unit_price
    return SicroComparison(
        price=price,
        comparable=True,
        difference=difference.quantize(Decimal("0.0001")),
        difference_percent=(difference / price.unit_price * 100).quantize(PERCENT),
    )
