"""Relatório auxiliar de transportes (UC-10): cálculo puro, sem Django.

Para cada serviço, o fator de cada item transportado × transporte é a soma,
nas composições do serviço, de `fator da composição no serviço × fator de
transporte da composição` (t por unidade do serviço). Com a quantidade do
serviço vem a massa (t); com a distância do tipo de via da rota, o momento
de transporte (t·km).

Os tipos de via de um item são trechos do mesmo percurso: LN, RP e PV
levam a mesma massa por caminhos diferentes. Por isso a massa do item é a
maior entre as vias e a DMT é momento total ÷ massa. A DMT de um material
no orçamento é a média das DMTs dos serviços ponderada pela massa.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

VIAS = ("LN", "RP", "PV", "FO")
ZERO = Decimal("0")
MASS = Decimal("0.000001")
COMPOSITION_FACTOR = Decimal("0.0000000001")
KM = Decimal("0.001")
MOMENTUM = Decimal("0.000001")
UNIT_COST = Decimal("0.0001")


@dataclass(frozen=True)
class TransportFactor:
    """Fator de transporte de uma composição (t por unidade dela)."""

    item_code: str
    item_description: str
    item_unit: str
    item_group: str | None
    via: str
    transport_code: str
    transport_description: str
    transport_unit: str
    factor: Decimal


@dataclass(frozen=True)
class CompositionInput:
    composition_id: str
    reference_base_date: str
    factor: Decimal
    # BudgetComposition gravada (None no pedido de cálculo).
    id: int | None = None


@dataclass(frozen=True)
class ServiceInput:
    id: int
    label: int
    code: str
    description: str
    unit: str
    quantity: Decimal
    compositions: tuple[CompositionInput, ...]


@dataclass(frozen=True)
class Route:
    origin: str = ""
    destination: str = ""
    supplier_location_id: int | None = None
    km: dict[str, Decimal] = field(default_factory=dict)

    def distance(self, via: str) -> Decimal:
        return self.km.get(via, ZERO) or ZERO

    @property
    def total_km(self) -> Decimal:
        return sum((self.distance(via) for via in VIAS), ZERO)


@dataclass
class TransportLine:
    via: str
    transport_code: str
    transport_description: str
    transport_unit: str
    # t por unidade do serviço e no serviço.
    factor: Decimal
    mass: Decimal
    km: Decimal
    momentum: Decimal


@dataclass
class ItemLine:
    item_code: str
    item_description: str
    item_unit: str
    item_group: str | None
    mass_per_unit: Decimal
    mass: Decimal
    route: Route | None
    transports: list[TransportLine]
    momentum: Decimal
    dmt: Decimal | None


@dataclass
class ServiceReport:
    service: ServiceInput
    items: list[ItemLine]


@dataclass
class MaterialSummary:
    item_code: str
    item_description: str
    item_unit: str
    item_group: str | None
    mass: Decimal
    momentum: Decimal
    dmt: Decimal | None
    services: int
    services_without_route: int


@dataclass
class TransportSummary:
    transport_code: str
    transport_description: str
    transport_unit: str
    via: str
    momentum: Decimal
    reference_base_date: str


@dataclass
class TransportReport:
    services: list[ServiceReport]
    materials: list[MaterialSummary]
    transports: list[TransportSummary]


def _dmt(momentum: Decimal, mass: Decimal) -> Decimal | None:
    if mass <= 0:
        return None
    return (momentum / mass).quantize(KM)


def build_report(
    services: list[ServiceInput],
    factors: dict[tuple[str, str], list[TransportFactor]],
    routes: dict[tuple[int, str], Route],
) -> TransportReport:
    service_reports: list[ServiceReport] = []
    by_material: dict[str, dict] = {}
    by_transport: dict[str, dict] = {}

    for service in services:
        lines: dict[tuple[str, str, str], TransportLine] = {}
        items: dict[str, dict] = {}
        dates: dict[str, str] = {}

        for composition in service.compositions:
            key = (composition.composition_id, composition.reference_base_date)
            for tf in factors.get(key, []):
                line_key = (tf.item_code, tf.via, tf.transport_code)
                line = lines.get(line_key)
                if line is None:
                    line = TransportLine(
                        via=tf.via,
                        transport_code=tf.transport_code,
                        transport_description=tf.transport_description,
                        transport_unit=tf.transport_unit,
                        factor=ZERO,
                        mass=ZERO,
                        km=ZERO,
                        momentum=ZERO,
                    )
                    lines[line_key] = line
                    items.setdefault(
                        tf.item_code,
                        {
                            "description": tf.item_description,
                            "unit": tf.item_unit,
                            "group": tf.item_group,
                            "lines": [],
                        },
                    )["lines"].append(line)
                    dates.setdefault(tf.transport_code, composition.reference_base_date)
                line.factor += composition.factor * tf.factor

        item_lines: list[ItemLine] = []
        for item_code in sorted(items):
            info = items[item_code]
            route = routes.get((service.id, item_code))
            transport_lines = sorted(
                info["lines"],
                key=lambda line: (VIAS.index(line.via) if line.via in VIAS else 9, line.transport_code),
            )
            for line in transport_lines:
                line.mass = (line.factor * service.quantity).quantize(MASS)
                line.km = route.distance(line.via) if route else ZERO
                line.momentum = (line.factor * service.quantity * line.km).quantize(MOMENTUM)
                line.factor = line.factor.quantize(MASS)

                summary = by_transport.setdefault(
                    line.transport_code,
                    {
                        "description": line.transport_description,
                        "unit": line.transport_unit,
                        "via": line.via,
                        "momentum": ZERO,
                        "date": dates[line.transport_code],
                    },
                )
                summary["momentum"] += line.momentum

            road = [line for line in transport_lines if line.via != "FO"]
            rail = [line for line in transport_lines if line.via == "FO"]
            # Vias rodoviárias são trechos do mesmo percurso; ferrovia,
            # quando houver, é outro percurso da mesma carga.
            mass = max(
                (line.mass for line in road or rail),
                default=ZERO,
            )
            factor = max(
                (line.factor for line in road or rail),
                default=ZERO,
            )
            momentum = sum((line.momentum for line in transport_lines), ZERO)

            item_lines.append(
                ItemLine(
                    item_code=item_code,
                    item_description=info["description"],
                    item_unit=info["unit"],
                    item_group=info["group"],
                    mass_per_unit=factor,
                    mass=mass,
                    route=route,
                    transports=transport_lines,
                    momentum=momentum,
                    dmt=_dmt(momentum, mass),
                )
            )

            material = by_material.setdefault(
                item_code,
                {
                    "description": info["description"],
                    "unit": info["unit"],
                    "group": info["group"],
                    "mass": ZERO,
                    "momentum": ZERO,
                    "services": 0,
                    "without_route": 0,
                },
            )
            material["mass"] += mass
            material["momentum"] += momentum
            material["services"] += 1
            if route is None or route.total_km <= 0:
                material["without_route"] += 1

        service_reports.append(ServiceReport(service=service, items=item_lines))

    materials = [
        MaterialSummary(
            item_code=code,
            item_description=data["description"],
            item_unit=data["unit"],
            item_group=data["group"],
            mass=data["mass"],
            momentum=data["momentum"],
            dmt=_dmt(data["momentum"], data["mass"]),
            services=data["services"],
            services_without_route=data["without_route"],
        )
        for code, data in sorted(by_material.items())
    ]

    transports = [
        TransportSummary(
            transport_code=code,
            transport_description=data["description"],
            transport_unit=data["unit"],
            via=data["via"],
            momentum=data["momentum"],
            reference_base_date=data["date"],
        )
        for code, data in sorted(by_transport.items())
    ]

    return TransportReport(
        services=service_reports,
        materials=materials,
        transports=transports,
    )


def embedded_unit_costs(
    service: ServiceInput,
    factors: dict[tuple[str, str], list[TransportFactor]],
    routes: dict[tuple[int, str], Route],
    prices: dict[tuple[str, str], Decimal],
) -> dict[tuple[str, str], Decimal]:
    """Custo do transporte por unidade de cada composição do serviço.

    Σ fator (t/unidade) × km da via na rota do serviço × preço do
    transporte (R$/t·km). Transporte sem preço em `prices` fica de fora.
    """

    costs: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)

    for composition in service.compositions:
        key = (composition.composition_id, composition.reference_base_date)
        total = ZERO
        for tf in factors.get(key, []):
            route = routes.get((service.id, tf.item_code))
            if route is None:
                continue
            km = route.distance(tf.via)
            price = prices.get((tf.transport_code, composition.reference_base_date))
            if km <= 0 or price is None:
                continue
            total += tf.factor * km * price
        costs[key] = total.quantize(UNIT_COST)

    return dict(costs)


def priced_transports(
    service: ServiceInput,
    factors: dict[tuple[str, str], list[TransportFactor]],
    routes: dict[tuple[int, str], Route],
) -> set[tuple[str, str]]:
    """Transportes (código, data-base) que precisam de preço no serviço."""

    needed: set[tuple[str, str]] = set()
    for composition in service.compositions:
        key = (composition.composition_id, composition.reference_base_date)
        for tf in factors.get(key, []):
            route = routes.get((service.id, tf.item_code))
            if route is not None and route.distance(tf.via) > 0:
                needed.add((tf.transport_code, composition.reference_base_date))
    return needed


@dataclass(frozen=True)
class TransportComposition:
    """Composição de transporte de uma composição principal do serviço.

    factor = momento por unidade do serviço (t·km): fator da composição no
    serviço × t do material por unidade da composição × km da via na rota.
    Quantidade do serviço × factor = momento do transporte no serviço.
    """

    parent_id: int | None
    transport_code: str
    transport_description: str
    transport_unit: str
    reference_base_date: str
    factor: Decimal


def transport_compositions(
    service: ServiceInput,
    factors: dict[tuple[str, str], list[TransportFactor]],
    routes: dict[tuple[int, str], Route],
) -> list[TransportComposition]:
    """Composições de transporte a importar no serviço, uma por composição
    principal e composição de transporte (vias e materiais da mesma
    composição de transporte somados). Sem rota ou sem km, não entra."""

    result: list[TransportComposition] = []
    for composition in service.compositions:
        key = (composition.composition_id, composition.reference_base_date)
        totals: dict[str, list] = {}
        for tf in factors.get(key, []):
            route = routes.get((service.id, tf.item_code))
            if route is None:
                continue
            km = route.distance(tf.via)
            if km <= 0:
                continue
            entry = totals.setdefault(tf.transport_code, [tf.transport_description, tf.transport_unit, ZERO])
            entry[2] += composition.factor * tf.factor * km
        for code in sorted(totals):
            description, unit, total = totals[code]
            factor = total.quantize(COMPOSITION_FACTOR)
            if factor > 0:
                result.append(
                    TransportComposition(
                        parent_id=composition.id,
                        transport_code=code,
                        transport_description=description,
                        transport_unit=unit,
                        reference_base_date=composition.reference_base_date,
                        factor=factor,
                    )
                )
    return result
