"""Cotação posta na obra (UC-8b): frete do fornecedor até o destino.

O frete segue o SICRO: para cada tipo de via (LN, RP, PV, FO) com
distância, km × custo unitário da composição de transporte que o SICRO usa
para o material naquela via (R$/t·km). A soma é o frete por tonelada; vezes
a massa por unidade do SICRO (t/m³, t/un...) é o frete por unidade do
SICRO. Somado ao preço da cotação já convertido para a unidade do SICRO e
reajustado para a data-base, dá o preço posto na obra.

As distâncias vêm da cotação no orçamento; sem elas, da rota do material
cadastrada nos transportes do orçamento (UC-10), média ponderada pela
massa dos serviços que o transportam. Cálculo puro, sem Django.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from quotations.domain.sicro import PRICE, normalize_unit

VIAS = ("LN", "RP", "PV", "FO")
VIA_NAMES = {
    "LN": "leito natural",
    "RP": "revestimento primário",
    "PV": "rodovia pavimentada",
    "FO": "ferrovia",
}
ZERO = Decimal("0")
KM = Decimal("0.001")
MASS_UNITS = {"t", "ton", "tonelada"}

SOURCE_QUOTATION = "QUOTATION"
SOURCE_BUDGET = "BUDGET"


@dataclass(frozen=True)
class TransportOption:
    """Composição de transporte do SICRO para o material numa via."""

    via: str
    code: str
    description: str
    unit: str


@dataclass(frozen=True)
class MaterialTransport:
    """Massa por unidade e transportes do material (pricebook)."""

    code: str
    unit: str
    mass_per_unit: Decimal
    data_base: str
    substituted: bool
    transports: dict[str, TransportOption]


@dataclass(frozen=True)
class RouteSuggestion:
    origin: str
    destination: str
    km: dict[str, Decimal]
    services: int


@dataclass(frozen=True)
class DeliveryLine:
    via: str
    km: Decimal
    transport_code: str
    transport_description: str
    # R$ por t·km e R$ por t neste trecho.
    unit_cost: Decimal
    cost_per_ton: Decimal


@dataclass
class Delivery:
    source: str | None
    destination: str
    km: dict[str, Decimal]
    suggestion: RouteSuggestion | None
    mass_per_unit: Decimal | None = None
    mass_data_base: str | None = None
    mass_substituted: bool = False
    lines: list[DeliveryLine] = field(default_factory=list)
    cost_per_ton: Decimal | None = None
    cost_per_unit: Decimal | None = None
    delivered_unit_price: Decimal | None = None
    error: str | None = None


def has_km(km: dict[str, Decimal]) -> bool:
    return any((km.get(via) or ZERO) > 0 for via in VIAS)


def suggest_route(uses: list[tuple[Decimal, str, str, dict[str, Decimal]]]) -> RouteSuggestion | None:
    """Rota do material no orçamento: (massa, origem, destino, km por via)
    de cada serviço que o transporta com distância. A distância de cada via
    é a média ponderada pela massa; origem e destino, os do serviço de
    maior massa."""
    routed = [use for use in uses if has_km(use[3])]
    if not routed:
        return None
    total = sum((mass for mass, *_ in routed), ZERO)
    if total <= 0:
        weights = [Decimal(1)] * len(routed)
        total = Decimal(len(routed))
    else:
        weights = [mass for mass, *_ in routed]
    km = {
        via: (
            sum(((use[3].get(via) or ZERO) * weight for use, weight in zip(routed, weights)), ZERO) / total
        ).quantize(KM)
        for via in VIAS
    }
    heaviest = max(routed, key=lambda use: use[0])
    return RouteSuggestion(origin=heaviest[1], destination=heaviest[2], km=km, services=len(routed))


def in_sicro_unit(unit: str, sicro_unit: str, factor: Decimal | None) -> bool:
    return factor is not None or normalize_unit(unit) == normalize_unit(sicro_unit)


def delivery(
    *,
    own_km: dict[str, Decimal],
    destination: str,
    suggestion: RouteSuggestion | None,
    sicro_unit: str,
    material: MaterialTransport | None,
    prices: dict[str, Decimal],
    base_price: Decimal | None,
    base_price_problem: str | None = None,
) -> Delivery:
    """Frete e preço posto na obra de uma cotação do orçamento.

    prices: custo unitário (R$/t·km) por código de composição de transporte.
    base_price: preço da cotação na unidade do SICRO, reajustado; None com
    base_price_problem dizendo por quê.
    """
    if has_km(own_km):
        result = Delivery(SOURCE_QUOTATION, destination, own_km, suggestion)
    elif suggestion is not None:
        result = Delivery(SOURCE_BUDGET, suggestion.destination, suggestion.km, suggestion)
    else:
        result = Delivery(None, destination, own_km, None)
        result.error = (
            "Sem distância: informe os km por tipo de via na cotação ou cadastre a rota do "
            "material nos transportes do orçamento."
        )
        return result

    if normalize_unit(sicro_unit) in MASS_UNITS:
        result.mass_per_unit = Decimal(1)
    elif material is not None:
        result.mass_per_unit = material.mass_per_unit
        result.mass_data_base = material.data_base
        result.mass_substituted = material.substituted
    if result.mass_per_unit is None:
        result.error = f"Massa por unidade ({sicro_unit}) do material não encontrada nos analíticos do SICRO."
        return result

    total = ZERO
    for via in VIAS:
        km = result.km.get(via) or ZERO
        if km <= 0:
            continue
        option = material.transports.get(via) if material else None
        if option is None:
            result.error = f"O SICRO não tem composição de transporte do material em {VIA_NAMES[via]}."
            return result
        unit_cost = prices.get(option.code)
        if unit_cost is None:
            result.error = f"Custo do transporte {option.code} ({VIA_NAMES[via]}) indisponível."
            return result
        cost = km * unit_cost
        total += cost
        result.lines.append(
            DeliveryLine(via, km, option.code, option.description, unit_cost, cost.quantize(PRICE))
        )

    result.cost_per_ton = total.quantize(PRICE)
    result.cost_per_unit = (total * result.mass_per_unit).quantize(PRICE)
    if base_price is None:
        result.error = base_price_problem
    else:
        result.delivered_unit_price = (base_price + result.cost_per_unit).quantize(PRICE)
    return result
