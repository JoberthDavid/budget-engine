"""Materiais asfálticos (UC-11): preço posto na obra por origem.

Decidido com o usuário, a partir da planilha de referência:

    preço ANP (R$/t, sem tributos, UF da origem, mês ≤ data-base)
      × reajuste até a data-base (série de índices do orçamento)  = preço reajustado
    preço reajustado ÷ (1 − ICMS da UF da origem) × fator do BDI = preço com tributos
    frete = Σ km da via × custo da composição de transporte do SICRO (R$/t·km)
    frete ÷ (1 − ICMS) × fator do BDI                            = frete com tributos
    preço com tributos + frete com tributos                      = posto na obra

O fator do BDI é o PV/CD do BDI do orçamento escolhido para os materiais
asfálticos (tabela de BDI). Por material, a origem adotada é a de menor
preço posto na obra. Cálculo puro, sem Django.
"""

from __future__ import annotations

import math

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

VIAS = ("LN", "RP", "PV", "FO")
VIA_NAMES = {
    "LN": "leito natural",
    "RP": "revestimento primário",
    "PV": "rodovia pavimentada",
    "FO": "ferrovia",
}
ZERO = Decimal("0")
HUNDRED = Decimal("100")
PRICE = Decimal("0.0001")


@dataclass(frozen=True)
class Material:
    code: str
    description: str
    unit: str
    anp_product_id: int | None = None
    anp_product_name: str | None = None


@dataclass(frozen=True)
class OriginRecord:
    """Refinaria ou distribuidora cadastrada no pricebook-engine."""

    id: int
    name: str
    municipality: str
    uf: str
    # Ids de produto ANP fornecidos; vazio = todos.
    product_ids: tuple[int, ...]
    active: bool
    kind: str = ""
    latitude: Decimal | None = None
    longitude: Decimal | None = None


@dataclass(frozen=True)
class Origin:
    id: int
    name: str
    municipality: str
    uf: str
    # Ids de produto ANP fornecidos; vazio = todos.
    product_ids: tuple[int, ...]
    km: dict[str, Decimal]
    kind: str = ""
    latitude: Decimal | None = None
    longitude: Decimal | None = None

    def supplies(self, product_id: int | None) -> bool:
        return product_id is not None and (not self.product_ids or product_id in self.product_ids)


@dataclass(frozen=True)
class AnpPrice:
    month: date
    # Na unidade do SICRO (R$/t).
    price: Decimal
    # UF, ou "região X" quando a ANP não publica a UF.
    locality: str = ""


@dataclass(frozen=True)
class Transport:
    via: str
    code: str
    description: str


@dataclass(frozen=True)
class MaterialFreight:
    """Massa por unidade do SICRO (t) e transportes do material por via."""

    mass_per_unit: Decimal
    transports: dict[str, Transport]


@dataclass(frozen=True)
class FreightLine:
    via: str
    km: Decimal
    transport_code: str
    transport_description: str
    unit_cost: Decimal
    cost: Decimal


@dataclass
class OriginResult:
    origin: Origin
    icms: Decimal | None = None
    anp_month: date | None = None
    anp_locality: str | None = None
    anp_price: Decimal | None = None
    adjustment_factor: Decimal | None = None
    adjusted_price: Decimal | None = None
    price_with_taxes: Decimal | None = None
    freight_lines: list[FreightLine] = field(default_factory=list)
    freight: Decimal | None = None
    freight_with_taxes: Decimal | None = None
    delivered_price: Decimal | None = None
    adopted: bool = False
    error: str | None = None


@dataclass
class MaterialResult:
    material: Material
    origins: list[OriginResult]

    @property
    def adopted(self) -> OriginResult | None:
        return next((item for item in self.origins if item.adopted), None)


def taxed(value: Decimal, icms: Decimal, bdi_factor: Decimal) -> Decimal:
    """ICMS "por dentro" e BDI: valor ÷ (1 − ICMS) × PV/CD."""
    return (value / (1 - icms / HUNDRED) * bdi_factor).quantize(PRICE)


def origin_result(
    *,
    material: Material,
    origin: Origin,
    icms: Decimal | None,
    anp: AnpPrice | None,
    adjustment: tuple[Decimal | None, str | None],
    target: date,
    bdi_factor: Decimal | None,
    freight_data: MaterialFreight | None,
    prices: dict[str, Decimal],
) -> OriginResult:
    """adjustment: (fator do reajuste do mês da ANP até a data-base, erro)."""
    result = OriginResult(origin=origin, icms=icms)

    if material.anp_product_id is None:
        result.error = "Vincule este material SICRO a um produto da ANP."
        return result
    if anp is None:
        result.error = f"A ANP não tem preço do material em {origin.uf} até {target:%m/%Y}."
        return result
    result.anp_month, result.anp_price, result.anp_locality = anp.month, anp.price, anp.locality

    factor, problem = adjustment
    if factor is None:
        result.error = problem or "Sem reajuste até a data-base."
        return result
    result.adjustment_factor = factor
    result.adjusted_price = (anp.price * factor).quantize(PRICE)

    if icms is None:
        result.error = f"Informe a alíquota de ICMS de {origin.uf} no admin do pricebook-engine."
        return result
    if bdi_factor is None:
        result.error = "Escolha o BDI dos materiais asfálticos do orçamento."
        return result
    # O preço com ICMS e BDI não depende do frete: sai mesmo sem transporte.
    result.price_with_taxes = taxed(result.adjusted_price, icms, bdi_factor)

    transports = freight_data.transports if freight_data else {}
    freight = ZERO
    for via in VIAS:
        km = origin.km.get(via) or ZERO
        if km <= 0:
            continue
        transport = transports.get(via)
        if transport is None:
            result.error = (
                f"Sem composição de transporte em {VIA_NAMES[via]}: o SICRO não transporta o material; "
                "escolha o transporte dos materiais asfálticos do orçamento."
            )
            return result
        unit_cost = prices.get(transport.code)
        if unit_cost is None:
            result.error = f"Custo do transporte {transport.code} ({VIA_NAMES[via]}) indisponível."
            return result
        cost = (km * unit_cost).quantize(PRICE)
        freight += cost
        result.freight_lines.append(
            FreightLine(via, km, transport.code, transport.description, unit_cost, cost)
        )
    mass = freight_data.mass_per_unit if freight_data else Decimal(1)
    # Frete por unidade do SICRO: R$/t × t por unidade.
    result.freight = (freight * mass).quantize(PRICE)
    result.freight_with_taxes = taxed(result.freight, icms, bdi_factor)
    result.delivered_price = (result.price_with_taxes + result.freight_with_taxes).quantize(PRICE)
    if not any((origin.km.get(via) or ZERO) > 0 for via in VIAS):
        result.error = "Sem distância: o preço posto na obra está sem frete."
    return result


def adopt(results: list[OriginResult]) -> None:
    """Marca a origem de menor preço posto na obra (só entre as que têm distância)."""
    candidates = [
        item for item in results
        if item.delivered_price is not None and item.freight_lines
    ]
    if not candidates:
        return
    best = min(candidates, key=lambda item: (item.delivered_price, item.origin.id))
    best.adopted = True


# ----------------------------------------------------------------------
# Sugestão de km pelas coordenadas
# ----------------------------------------------------------------------

EARTH_RADIUS_KM = 6371.0088


def straight_km(lat1, lon1, lat2, lon2) -> Decimal:
    """Distância em linha reta (círculo máximo, haversine), em km, 1 casa."""
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = phi2 - phi1
    dlambda = math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    km = 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))
    return Decimal(str(round(km, 1)))


def suggested_km(origin: Origin, destination: tuple | None, factor: Decimal) -> tuple[Decimal | None, Decimal | None]:
    """(linha reta, sugerido = linha reta × fator de sinuosidade); None sem coordenadas."""
    if destination is None or origin.latitude is None or origin.longitude is None:
        return None, None
    straight = straight_km(origin.latitude, origin.longitude, *destination)
    return straight, (straight * factor).quantize(Decimal("0.1"))

