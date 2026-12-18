"""Cálculo do PATO (UC-12), sem banco.

Quantidade de trabalho do serviço no ano:
    INVENTORY_X_EFFORT: inventário × nível de esforço
                        (nível de esforço = NER do orçamento quando a
                        fonte é NER: ciclos de roçada por ano)
    DIRECT:             quantidade informada
Quantidade de cada composição = quantidade de trabalho × fator da
composição no serviço (o mesmo fator do orçamento).
Custo da composição no plano = quantidade × custo unitário do orçamento;
o preço usa o preço unitário com BDI. Valores arredondados como no
cálculo do orçamento: quantidades em 4 casas, dinheiro em 2.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

QUANTITY = Decimal("0.0001")
CENTS = Decimal("0.01")

INVENTORY_X_EFFORT = "INVENTORY_X_EFFORT"
DIRECT = "DIRECT"
EFFORT_NER = "NER"


@dataclass(frozen=True)
class Measurement:
    quantity_mode: str = INVENTORY_X_EFFORT
    inventory_quantity: Decimal = Decimal("0")
    effort_source: str = "MANUAL"
    effort_level: Decimal = Decimal("0")
    direct_quantity: Decimal = Decimal("0")


@dataclass(frozen=True)
class WorkQuantity:
    effort_level: Decimal
    quantity: Decimal
    # Fonte NER sem NER no orçamento: esforço 0 e aviso.
    missing_ner: bool = False


def quantize(value: Decimal, places: Decimal = QUANTITY) -> Decimal:
    return Decimal(value).quantize(places, rounding=ROUND_HALF_UP)


def work_quantity(measurement: Measurement, ner: int | None) -> WorkQuantity:
    if measurement.quantity_mode == DIRECT:
        return WorkQuantity(effort_level=Decimal("0"), quantity=quantize(measurement.direct_quantity))

    missing = False
    if measurement.effort_source == EFFORT_NER:
        missing = ner is None
        effort = Decimal(ner or 0)
    else:
        effort = Decimal(measurement.effort_level)
    return WorkQuantity(
        effort_level=effort,
        quantity=quantize(Decimal(measurement.inventory_quantity) * effort),
        missing_ner=missing,
    )


def composition_quantity(work: Decimal, factor: Decimal) -> Decimal:
    return quantize(Decimal(work) * Decimal(factor))


def money(quantity: Decimal, unit_value: Decimal) -> Decimal:
    return quantize(Decimal(quantity) * Decimal(unit_value), CENTS)
