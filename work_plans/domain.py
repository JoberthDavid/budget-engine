"""Regras puras do plano de trabalho (UC-12)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

QUANTITY_PLACES = Decimal("0.0001")


def quantize(value: Decimal) -> Decimal:
    return Decimal(value).quantize(QUANTITY_PLACES, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Measurement:
    quantity_mode: str
    inventory_quantity: Decimal
    effort_source: str
    effort_level: Decimal
    direct_quantity: Decimal


@dataclass(frozen=True)
class WorkQuantity:
    quantity: Decimal
    effort_level: Decimal
    # Esforço pelo NER, mas o orçamento não tem NER vinculado (esforço 0).
    missing_ner: bool = False


def work_quantity(measurement: Measurement, ner) -> WorkQuantity:
    """Inventário × esforço (digitado ou o NER do orçamento), ou a direta."""
    if measurement.quantity_mode == "DIRECT":
        return WorkQuantity(quantize(measurement.direct_quantity), Decimal("0"))
    if measurement.effort_source == "NER":
        effort = Decimal(str(ner)) if ner is not None else Decimal("0")
        missing = ner is None
    else:
        effort, missing = Decimal(measurement.effort_level), False
    return WorkQuantity(quantize(Decimal(measurement.inventory_quantity) * effort), effort, missing)


def composition_quantity(service_quantity: Decimal, factor: Decimal) -> Decimal:
    return quantize(Decimal(service_quantity) * Decimal(factor))
