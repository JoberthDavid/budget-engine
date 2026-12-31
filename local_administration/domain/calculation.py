"""Dimensionamento da administração local de conservação rodoviária.

Só contas: recebe o que o usuário informou e devolve as linhas com a
quantidade mensal de referência, a adotada e a da composição (todo o
prazo). Sem banco e sem HTTP.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal

from local_administration.domain import reference as ref

ZERO = Decimal(0)
ONE = Decimal(1)
MONTHLY = Decimal("0.000001")
QUANTITY = Decimal("0.0000001")
USE = Decimal("0.000001")

MEAN = "MEAN"
PEAK = "PEAK"


@dataclass(frozen=True)
class Adjustment:
    # Nulo = a quantidade de referência.
    quantity: Decimal | None = None
    substitute_code: str = ""
    justification: str = ""


@dataclass(frozen=True)
class Extra:
    code: str
    quantity: Decimal
    justification: str = ""


@dataclass(frozen=True)
class Control:
    """Serviço do orçamento associado a uma família do manual."""

    family: str
    service_quantity: Decimal
    conversion_factor: Decimal = ONE
    hourly_production: Decimal | None = None


@dataclass(frozen=True)
class Inputs:
    months: int | None = None
    lane_km: Decimal | None = None
    # Mão de obra ordinária: média mensal ou já no pico do histograma.
    workers: Decimal | None = None
    workers_basis: str = MEAN
    adjustments: dict[str, Adjustment] = field(default_factory=dict)
    extras: tuple[Extra, ...] = ()
    controls: tuple[Control, ...] = ()


@dataclass
class Line:
    key: str
    parcel: str
    kind: str
    # Código indicado pelo manual e o adotado (o equivalente, se houver).
    reference_code: str
    code: str
    description: str
    source: str
    # Quantidades por mês; nulas = falta algum dado.
    reference_quantity: Decimal | None
    quantity: Decimal | None
    justification: str = ""
    adjusted: bool = False
    # Motorista já incluído no custo do veículo: não entra na composição.
    driver_included: bool = False
    # Quantidade na composição (mês ou h) e utilização operativa.
    total: Decimal | None = None
    use: Decimal | None = None

    @property
    def group(self) -> str:
        return "MO" if self.kind == ref.LABOR else "EQ"

    @property
    def unit(self) -> str:
        return "mês" if self.kind == ref.LABOR else "h"


@dataclass
class Result:
    lines: list[Line]
    linked_coefficient: Decimal | None
    laboratory_teams: Decimal
    forestry_teams: Decimal
    # Profissionais no mês de pico (Equação 18), sem a segurança do trabalho.
    peak_workers: Decimal | None
    missing: list[str]


def lane_km(
    length: Decimal | None, dual_km: Decimal = ZERO, third_lane_km: Decimal = ZERO, manual: Decimal | None = None
) -> Decimal | None:
    """km de faixa: o digitado ou extensão × 2, mais 2 faixas por km de
    pista dupla e os km de terceira faixa."""
    if manual is not None:
        return manual
    if length is None:
        return None
    return length * 2 + dual_km * 2 + third_lane_km


def linked_coefficient(lanes: Decimal | None) -> Decimal | None:
    """Equação 1, fracionada; até 200 km de faixa vale a equipe mínima."""
    if lanes is None:
        return None
    return max(ONE, ONE + (lanes - ref.REFERENCE_LANE_KM) / ref.REFERENCE_LANE_KM)


def control_teams(control: Control) -> Decimal | None:
    """Equipes × mês do serviço (Equações 14, 15 e 16)."""
    family = ref.FAMILY_BY_KEY[control.family]
    quantity = control.service_quantity * control.conversion_factor
    if family.key == ref.FORESTRY_FAMILY:
        if not control.hourly_production:
            return None
        return quantity / (control.hourly_production * ref.MONTH_HOURS)
    if family.coefficient is not None:
        return quantity * family.coefficient
    return quantity / family.capacity


def safety_technicians(workers: Decimal) -> int | None:
    """Tabela 22, grau de risco 3; acima de 500 o manual não define."""
    people = workers.to_integral_value(rounding=ROUND_CEILING)
    for limit, quantity in ((100, 0), (250, 1), (500, 2)):
        if people <= limit:
            return quantity
    return None


def mean_workers(hours: Decimal, months_of_work: Decimal, months: int) -> Decimal:
    """Mão de obra ordinária média pelas horas (e meses) do orçamento."""
    return (hours / ref.MONTH_HOURS + months_of_work) / months


def _apply(line: Line, adjustment: Adjustment | None) -> None:
    line.quantity = line.reference_quantity
    if adjustment is None:
        return
    line.justification = adjustment.justification
    if adjustment.quantity is not None:
        line.quantity = adjustment.quantity
        line.adjusted = True
    for option in ref.EQUIVALENTS.get(line.reference_code, ()):
        if option.code == adjustment.substitute_code:
            line.code, line.description = option.code, option.description


def _headcount(lines: list[Line], parcel: str) -> Decimal | None:
    quantities = [line.quantity for line in lines if line.parcel == parcel and line.kind == ref.LABOR]
    return None if any(value is None for value in quantities) else sum(quantities, ZERO)


def calculate(inputs: Inputs) -> Result:
    missing: list[str] = []
    months = Decimal(inputs.months) if inputs.months else None
    if months is None:
        missing.append("o prazo da obra: configure o cronograma do orçamento")
    coefficient = linked_coefficient(inputs.lane_km)
    if coefficient is None:
        missing.append("os km de faixa: informe a extensão nos domínios do orçamento ou no canteiro, ou digite o total")

    laboratory = forestry = ZERO
    for control in inputs.controls:
        teams = control_teams(control)
        if teams is None:
            missing.append("a produção horária do serviço associado ao manejo florestal")
        elif control.family == ref.FORESTRY_FAMILY:
            forestry += teams
        else:
            laboratory += teams

    lines: list[Line] = []
    for item in ref.LINES:
        quantity: Decimal | None = item.quantity
        if item.parcel == ref.LINKED:
            quantity = None if coefficient is None else quantity * coefficient
        elif item.parcel == ref.VARIABLE:
            teams = forestry if item.key == ref.FORESTRY_KEY else laboratory
            # Média mensal; a composição leva equipes × mês (Equação 17).
            quantity = ZERO if not teams else (quantity * teams / months if months else None)
        line = Line(
            key=item.key, parcel=item.parcel, kind=item.kind, reference_code=item.code, code=item.code,
            description=item.description, source=item.source, reference_quantity=quantity, quantity=quantity,
        )
        if item.parcel != ref.SAFETY:
            _apply(line, inputs.adjustments.get(item.key))
        lines.append(line)
    for extra in inputs.extras:
        kind, description = ref.EXTRAS[extra.code]
        lines.append(Line(
            key=f"extra.{extra.code}", parcel=ref.FIXED, kind=kind, reference_code=extra.code, code=extra.code,
            description=description, source="Incluído", reference_quantity=ZERO, quantity=extra.quantity,
            justification=extra.justification, adjusted=True,
        ))

    # Equação 18: os motoristas contam, mesmo os incluídos no veículo.
    parts = [_headcount(lines, parcel) for parcel in (ref.FIXED, ref.LINKED, ref.VARIABLE)]
    peak = None
    if inputs.workers is not None and all(part is not None for part in parts):
        ordinary = inputs.workers if inputs.workers_basis == PEAK else inputs.workers * ref.PEAK_FACTOR
        peak = ordinary + parts[0] + parts[1] + parts[2] * ref.PEAK_FACTOR

    safety = next(line for line in lines if line.parcel == ref.SAFETY)
    technicians = None if peak is None else safety_technicians(peak)
    safety.reference_quantity = None if technicians is None else Decimal(technicians)
    _apply(safety, inputs.adjustments.get(safety.key))
    if safety.quantity is None:
        if inputs.workers is None:
            missing.append("a mão de obra ordinária: estime pelas horas do orçamento ou digite")
        elif peak is not None:
            missing.append(
                "a quantidade de técnicos de segurança: o manual só define até 500 funcionários, ajuste a linha"
            )

    by_key = {line.key: line for line in lines}
    for vehicle_key, driver_key in ref.DRIVER_OF.items():
        vehicle = by_key[vehicle_key]
        option = next((o for o in ref.EQUIVALENTS[vehicle.reference_code] if o.code == vehicle.code), None)
        # Veículo zerado não leva motorista junto: a linha dele continua.
        by_key[driver_key].driver_included = bool(option and option.with_driver and vehicle.quantity)

    for line in lines:
        if line.kind == ref.VEHICLE:
            line.use = (ref.OPERATIVE_HOURS / ref.MONTH_HOURS).quantize(USE)
        elif line.kind == ref.HOURS:
            line.use = ONE
        if months is None or line.quantity is None:
            continue
        hours = ref.MONTH_HOURS if line.kind == ref.VEHICLE else ONE
        line.total = ZERO if line.driver_included else (line.quantity * hours * months).quantize(QUANTITY)

    return Result(
        lines=lines, linked_coefficient=coefficient, laboratory_teams=laboratory, forestry_teams=forestry,
        peak_workers=peak, missing=list(dict.fromkeys(missing)),
    )


def composition_rows(result: Result) -> list[dict]:
    """Linhas da composição: uma por código, somando as parcelas."""
    rows: dict[tuple, dict] = {}
    for line in result.lines:
        if not line.total:
            continue
        # A descrição sem o complemento da gerência, que vale para a soma.
        description = line.description.split(" - gerência")[0]
        row = rows.setdefault((line.group, line.code, line.use), {
            "input_group": line.group,
            "code": line.code,
            "description": description,
            "unit": line.unit,
            "quantity": ZERO,
            "input_use": line.use,
            "proprietary_item": "",
        })
        row["quantity"] += line.total
    return [rows[key] for key in sorted(rows, key=lambda key: (key[0], key[1], key[2] or ZERO))]
