"""Cronograma físico-financeiro (UC-06).

O cronograma guarda só o prazo, o mês de início e os percentuais mensais
de cada serviço. Os valores em reais saem do orçamento calculado: o valor
de um serviço é o seu preço com BDI (sem BDI, o preço é o custo).

Arredondamento: o valor de cada mês é arredondado em centavos e o último
mês com percentual recebe a diferença, para que a soma dos meses seja
exatamente o valor do serviço.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

HUNDRED = Decimal("100")
PERCENT = Decimal("0.0001")
CENTS = Decimal("0.01")

MAX_DURATION_MONTHS = 120

# Folga da soma dos percentuais de um serviço (100 % ± 0,01 %).
SUM_TOLERANCE = Decimal("0.01")

MONTH_LABELS = (
    "JAN", "FEV", "MAR", "ABR", "MAI", "JUN",
    "JUL", "AGO", "SET", "OUT", "NOV", "DEZ",
)


class ScheduleError(ValueError):
    """Distribuição inválida, com mensagem para o usuário."""


@dataclass(frozen=True)
class ScheduleMonth:
    number: int
    date: date
    label: str


@dataclass(frozen=True)
class ScheduleServiceRow:
    service_id: int
    code: str
    description: str
    unit: str
    quantity: Decimal
    total_value: Decimal | None
    percentages: tuple[Decimal, ...]
    values: tuple[Decimal, ...] | None


@dataclass(frozen=True)
class ScheduleTotals:
    total_value: Decimal
    monthly_values: tuple[Decimal, ...]
    monthly_percentages: tuple[Decimal, ...]
    accumulated_values: tuple[Decimal, ...]
    accumulated_percentages: tuple[Decimal, ...]
    monthly_average: Decimal


def first_of_month(value: date) -> date:
    return value.replace(day=1)


def add_months(value: date, months: int) -> date:
    index = value.month - 1 + months
    return date(value.year + index // 12, index % 12 + 1, 1)


def schedule_months(start_month: date, duration: int) -> tuple[ScheduleMonth, ...]:
    start = first_of_month(start_month)
    months = []
    for number in range(1, duration + 1):
        month_date = add_months(start, number - 1)
        months.append(
            ScheduleMonth(
                number=number,
                date=month_date,
                label=f"{MONTH_LABELS[month_date.month - 1]}/{month_date.year % 100:02d}",
            )
        )
    return tuple(months)


def even_distribution(duration: int) -> tuple[Decimal, ...]:
    """100 % divididos igualmente; o último mês fecha a soma."""
    if duration < 1:
        raise ScheduleError("O prazo precisa ter pelo menos um mês.")
    share = (HUNDRED / duration).quantize(PERCENT, rounding=ROUND_HALF_UP)
    percentages = [share] * duration
    percentages[-1] = HUNDRED - share * (duration - 1)
    return tuple(percentages)


def validate_percentages(
    percentages: list[Decimal] | tuple[Decimal, ...],
    duration: int,
    service_label: str,
) -> tuple[Decimal, ...]:
    if len(percentages) != duration:
        raise ScheduleError(
            f"O serviço {service_label} precisa de {duration} percentuais, "
            f"um por mês (recebidos {len(percentages)})."
        )
    normalized = []
    for value in percentages:
        value = Decimal(value)
        if value < 0 or value > HUNDRED:
            raise ScheduleError(
                f"O serviço {service_label} tem percentual fora de 0 a 100 %."
            )
        normalized.append(value.quantize(PERCENT, rounding=ROUND_HALF_UP))
    total = sum(normalized, Decimal("0"))
    if abs(total - HUNDRED) > SUM_TOLERANCE:
        raise ScheduleError(
            f"Os percentuais do serviço {service_label} somam "
            f"{total.normalize():f} %; precisam somar 100 %."
        )
    return tuple(normalized)


def distribute_value(
    total: Decimal,
    percentages: tuple[Decimal, ...],
) -> tuple[Decimal, ...]:
    """Valor de cada mês, em centavos; a sobra vai para o último mês com
    percentual, e a soma dá exatamente o total."""
    total = total.quantize(CENTS)
    percentage_sum = sum(percentages, Decimal("0"))
    if percentage_sum == 0:
        return tuple(Decimal("0.00") for _ in percentages)

    values = [
        (total * p / percentage_sum).quantize(CENTS, rounding=ROUND_HALF_UP)
        for p in percentages
    ]
    last = max(i for i, p in enumerate(percentages) if p > 0)
    values[last] += total - sum(values, Decimal("0.00"))
    return tuple(values)


def build_totals(rows: list[ScheduleServiceRow], duration: int) -> ScheduleTotals:
    monthly = [Decimal("0.00")] * duration
    for row in rows:
        for index, value in enumerate(row.values or ()):
            monthly[index] += value

    total = sum(monthly, Decimal("0.00"))
    accumulated_values = []
    running = Decimal("0.00")
    for value in monthly:
        running += value
        accumulated_values.append(running)

    def share(value: Decimal) -> Decimal:
        return (value / total * HUNDRED).quantize(PERCENT) if total > 0 else Decimal("0.0000")

    return ScheduleTotals(
        total_value=total,
        monthly_values=tuple(monthly),
        monthly_percentages=tuple(share(v) for v in monthly),
        accumulated_values=tuple(accumulated_values),
        accumulated_percentages=tuple(share(v) for v in accumulated_values),
        monthly_average=(total / duration).quantize(CENTS) if duration else Decimal("0.00"),
    )
