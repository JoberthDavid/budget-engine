"""Mobilização e desmobilização de equipamentos (UC-16), cálculo puro.

Uma rota por orçamento: da base (origem) até a obra, com a distância por
tipo de via. O tempo de ida é a soma de km / velocidade em cada via.

Por unidade de equipamento e por viagem (mobilização):

- TRANSPORTED (vai em um conjunto transportador, ex.: cavalo mecânico com
  semirreboque): o transportador vai carregado e volta vazio, mais o tempo
  de carga e descarga, ao custo horário produtivo (CHP) dele; o
  equipamento transportado fica parado na ida e na carga, ao custo
  horário improdutivo (CHI) dele.

      horas do transportador = 2 × ida + carga
      horas do equipamento   = ida + carga
      custo = horas do transportador × CHP do transportador
            + horas do equipamento × CHI do equipamento

- SELF_PROPELLED (vai rodando, ex.: caminhões): só a ida, ao CHP dele.

      custo = ida × CHP do equipamento

- EXCLUDED: fica fora (já está na obra, é ferramenta etc.).

Um transportador leva um equipamento por viagem. A desmobilização é a
viagem de volta, com o mesmo custo; o total é 2 × mobilização × quantidade.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

HOURS = Decimal("0.0001")
CENTS = Decimal("0.01")
ZERO = Decimal("0")

VIAS = ("LN", "RP", "PV")

TRANSPORTED = "TRANSPORTED"
SELF_PROPELLED = "SELF_PROPELLED"
EXCLUDED = "EXCLUDED"
MODES = (TRANSPORTED, SELF_PROPELLED, EXCLUDED)

# Velocidades médias iniciais (km/h), editáveis por orçamento.
DEFAULT_SPEEDS = {"LN": Decimal("15"), "RP": Decimal("25"), "PV": Decimal("40")}

DEFAULT_TRANSPORTER = "E9665"

# Transportadores sugeridos (o usuário pode informar outro código EQ).
TRANSPORTER_CODES = ("E9687", "E9508", "E9592", "E9665", "E9666", "E9018", "E9679")

# Equipamentos que vão rodando até a obra (começo da descrição SICRO).
_SELF_PROPELLED_PREFIXES = (
    "caminhão",
    "caminhonete",
    "camioneta",
    "cavalo mecânico",
    "veículo",
    "automóvel",
    "ônibus",
    "micro-ônibus",
    "micro ônibus",
    "van ",
    "picape",
    "pick-up",
    "pick up",
    "motocicleta",
)


def default_mode(description: str) -> str:
    text = description.strip().lower()
    return SELF_PROPELLED if text.startswith(_SELF_PROPELLED_PREFIXES) else TRANSPORTED


@dataclass(frozen=True)
class Route:
    km: dict[str, Decimal]
    speeds: dict[str, Decimal]
    loading_hours: Decimal = ZERO

    @property
    def total_km(self) -> Decimal:
        return sum((self.km.get(via, ZERO) for via in VIAS), ZERO)

    @property
    def one_way_hours(self) -> Decimal:
        hours = ZERO
        for via in VIAS:
            km = self.km.get(via, ZERO)
            if km:
                hours += km / self.speeds[via]
        return hours.quantize(HOURS, ROUND_HALF_UP)


@dataclass(frozen=True)
class EquipmentInput:
    code: str
    description: str
    productive_price: Decimal | None
    unproductive_price: Decimal | None
    quantity: int
    mode: str
    transporter_code: str | None = None
    transporter_price: Decimal | None = None


@dataclass(frozen=True)
class EquipmentCost:
    transporter_hours: Decimal
    equipment_hours: Decimal
    trip_cost: Decimal | None
    mobilization_cost: Decimal | None
    demobilization_cost: Decimal | None
    total_cost: Decimal | None
    # Preço que faltou (o custo fica None).
    missing_price: str | None


def equipment_cost(item: EquipmentInput, route: Route) -> EquipmentCost:
    one_way = route.one_way_hours

    if item.mode == EXCLUDED or item.quantity == 0:
        return EquipmentCost(ZERO, ZERO, ZERO, ZERO, ZERO, ZERO, None)

    if item.mode == SELF_PROPELLED:
        transporter_hours = ZERO
        equipment_hours = one_way
        if item.productive_price is None:
            return EquipmentCost(transporter_hours, equipment_hours, None, None, None, None, "CHP do equipamento")
        trip = equipment_hours * item.productive_price
    else:
        transporter_hours = (2 * one_way + route.loading_hours).quantize(HOURS, ROUND_HALF_UP)
        equipment_hours = (one_way + route.loading_hours).quantize(HOURS, ROUND_HALF_UP)
        if item.transporter_price is None:
            return EquipmentCost(transporter_hours, equipment_hours, None, None, None, None, "CHP do transportador")
        if item.unproductive_price is None:
            return EquipmentCost(transporter_hours, equipment_hours, None, None, None, None, "CHI do equipamento")
        trip = transporter_hours * item.transporter_price + equipment_hours * item.unproductive_price

    trip = trip.quantize(CENTS, ROUND_HALF_UP)
    mobilization = (trip * item.quantity).quantize(CENTS, ROUND_HALF_UP)
    return EquipmentCost(
        transporter_hours=transporter_hours,
        equipment_hours=equipment_hours,
        trip_cost=trip,
        mobilization_cost=mobilization,
        demobilization_cost=mobilization,
        total_cost=mobilization * 2,
        missing_price=None,
    )
