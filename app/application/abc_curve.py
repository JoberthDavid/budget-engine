"""Curva ABC das composições de um orçamento já calculado."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.domain.models import CalculatedBudget

DEFAULT_A_LIMIT = Decimal("80")
DEFAULT_B_LIMIT = Decimal("95")

HUNDRED = Decimal("100")
PERCENT = Decimal("0.0001")
QUANTITY = Decimal("0.000001")
CENTS = Decimal("0.01")


@dataclass(frozen=True)
class AbcCompositionItem:
    order: int
    composition_id: str
    reference_base_date: str
    # Soma de quantidade do serviço × fator, na unidade da composição.
    quantity: Decimal
    unit_cost: Decimal
    total_cost: Decimal
    total_price: Decimal
    participation: Decimal
    accumulated_participation: Decimal
    classification: str
    service_codes: tuple[str, ...]


@dataclass(frozen=True)
class AbcClassSummary:
    classification: str
    count: int
    total_cost: Decimal
    participation: Decimal


@dataclass(frozen=True)
class AbcCompositionCurve:
    a_limit: Decimal
    b_limit: Decimal
    total_cost: Decimal
    total_price: Decimal
    items: tuple[AbcCompositionItem, ...]
    classes: tuple[AbcClassSummary, ...]


def classify(accumulated_before: Decimal, a_limit: Decimal, b_limit: Decimal) -> str:
    """Classe pelo percentual acumulado antes do item.

    O item que cruza um limite fica na classe desse limite: a classe A
    vai até o primeiro item que alcança o limite A, e assim por diante.
    Assim, uma composição que sozinha passa de 80 % é A, e não C.
    """
    if accumulated_before < a_limit:
        return "A"
    if accumulated_before < b_limit:
        return "B"
    return "C"


def build_composition_curve(
    budget: CalculatedBudget,
    *,
    a_limit: Decimal = DEFAULT_A_LIMIT,
    b_limit: Decimal = DEFAULT_B_LIMIT,
) -> AbcCompositionCurve:
    if not (Decimal("0") < a_limit < b_limit <= HUNDRED):
        raise ValueError("Os limites precisam respeitar 0 < A < B ≤ 100.")

    # Uma composição tem uma só data-base de referência no orçamento
    # (o cálculo já recusa o conflito); por isso o código basta como chave.
    groups: dict[str, dict] = {}

    for service in budget.services:
        for composition in service.compositions:
            group = groups.setdefault(
                composition.composition_id,
                {
                    "reference_base_date": composition.reference_base_date,
                    "unit_cost": composition.unit_cost,
                    "quantity": Decimal("0"),
                    "total_cost": Decimal("0.00"),
                    "total_price": Decimal("0.00"),
                    "service_codes": [],
                },
            )
            group["quantity"] += service.quantity * composition.factor
            group["total_cost"] += composition.total_cost
            group["total_price"] += (
                composition.total_price
                if composition.total_price is not None
                else composition.total_cost
            )
            if service.code not in group["service_codes"]:
                group["service_codes"].append(service.code)

    ordered = sorted(
        groups.items(),
        key=lambda entry: (-entry[1]["total_cost"], entry[0]),
    )

    total_cost = sum((g["total_cost"] for _, g in ordered), Decimal("0.00"))
    total_price = sum((g["total_price"] for _, g in ordered), Decimal("0.00"))

    items: list[AbcCompositionItem] = []
    accumulated_cost = Decimal("0.00")

    for order, (composition_id, group) in enumerate(ordered, start=1):
        before = (
            accumulated_cost / total_cost * HUNDRED
            if total_cost > 0
            else Decimal("0")
        )
        accumulated_cost += group["total_cost"]

        if total_cost > 0:
            participation = group["total_cost"] / total_cost * HUNDRED
            accumulated = accumulated_cost / total_cost * HUNDRED
        else:
            participation = Decimal("0")
            accumulated = Decimal("0")

        items.append(
            AbcCompositionItem(
                order=order,
                composition_id=composition_id,
                reference_base_date=group["reference_base_date"],
                quantity=group["quantity"].quantize(QUANTITY),
                unit_cost=group["unit_cost"],
                total_cost=group["total_cost"].quantize(CENTS),
                total_price=group["total_price"].quantize(CENTS),
                participation=participation.quantize(PERCENT),
                accumulated_participation=accumulated.quantize(PERCENT),
                # A classe usa o acumulado sem arredondar.
                classification=classify(before, a_limit, b_limit),
                service_codes=tuple(group["service_codes"]),
            )
        )

    classes = []
    for classification in ("A", "B", "C"):
        members = [item for item in items if item.classification == classification]
        class_cost = sum((item.total_cost for item in members), Decimal("0.00"))
        classes.append(
            AbcClassSummary(
                classification=classification,
                count=len(members),
                total_cost=class_cost,
                participation=(
                    (class_cost / total_cost * HUNDRED).quantize(PERCENT)
                    if total_cost > 0
                    else Decimal("0.0000")
                ),
            )
        )

    return AbcCompositionCurve(
        a_limit=a_limit,
        b_limit=b_limit,
        total_cost=total_cost,
        total_price=total_price,
        items=tuple(items),
        classes=tuple(classes),
    )
