"""Relatório de mobilização e desmobilização de um orçamento (UC-16).

Os equipamentos são os insumos EQ das composições do orçamento, com o CHP
e o CHI já valorizados pelo composition-engine (mesma valorização e cache
da curva ABC de insumos). O CHP dos transportadores vem do pricebook, na
UF, data-base e desoneração do orçamento.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.api.abc_views import budget_calculation_request
from app.application.abc_inputs import CacheStats, value_compositions
from app.domain.models import ValidationIssue
from app.models import Budget
from mobilization.domain import calculation
from mobilization.domain.calculation import EquipmentCost, EquipmentInput, Route
from mobilization.models import BudgetMobilization, MobilizationComposition, MobilizationEquipment
from quotations.domain.sicro import PricebookError

ZERO = Decimal("0")


@dataclass(frozen=True)
class Transporter:
    code: str
    description: str
    productive_price: Decimal | None


@dataclass(frozen=True)
class EquipmentLine:
    code: str
    description: str
    productive_price: Decimal | None
    unproductive_price: Decimal | None
    composition_codes: tuple[str, ...]
    quantity: int
    mode: str
    # True quando o usuário ainda não mexeu: quantidade e modo são os padrões.
    default: bool
    transporter: Transporter | None
    cost: EquipmentCost


@dataclass(frozen=True)
class MobilizationReport:
    settings: BudgetMobilization
    route: Route
    transporters: tuple[Transporter, ...]
    equipments: tuple[EquipmentLine, ...]
    mobilization_cost: Decimal | None
    demobilization_cost: Decimal | None
    total_cost: Decimal | None
    issues: tuple[ValidationIssue, ...]
    cache: CacheStats


def settings_for(budget: Budget) -> BudgetMobilization:
    """Configuração gravada, ou uma não gravada com os padrões."""
    return BudgetMobilization.objects.filter(budget=budget).first() or BudgetMobilization(budget=budget)


def route_for(settings: BudgetMobilization) -> Route:
    return Route(
        km={"LN": settings.km_ln, "RP": settings.km_rp, "PV": settings.km_pv},
        speeds={"LN": settings.speed_ln, "RP": settings.speed_rp, "PV": settings.speed_pv},
        loading_hours=settings.loading_hours,
    )


def budget_equipments(valued, exclude=frozenset()) -> dict[str, dict]:
    """Equipamentos das composições valorizadas, por código (sem as de
    ``exclude``: a composição da própria mobilização)."""
    equipments: dict[str, dict] = {}
    for (composition_id, _), composition in sorted(valued.items()):
        if composition_id in exclude:
            continue
        for item in composition.inputs:
            if item.group != "EQ":
                continue
            entry = equipments.setdefault(
                item.code,
                {
                    "description": item.description,
                    "productive_price": item.productive_price,
                    "unproductive_price": item.unproductive_price,
                    "compositions": set(),
                },
            )
            entry["compositions"].add(composition_id)
    return equipments


def build_report(budget: Budget, inputs_port, inputs_cache, price_port, *, refresh: bool = False) -> MobilizationReport:
    settings = settings_for(budget)
    route = route_for(settings)

    request = budget_calculation_request(budget)
    valued, issues, cache_stats = value_compositions(request, inputs_port, inputs_cache, refresh=refresh)
    issues = list(issues)
    own = MobilizationComposition.objects.filter(budget=budget).values_list("main__code", flat=True).first()
    equipments = budget_equipments(valued, exclude={own} if own else frozenset())

    saved = {row.equipment_code: row for row in MobilizationEquipment.objects.filter(budget=budget)}

    transporter_codes = {settings.default_transporter_code, *calculation.TRANSPORTER_CODES}
    transporter_codes |= {row.transporter_code for row in saved.values() if row.transporter_code}

    prices = {}
    try:
        prices = price_port.prices(
            transporter_codes,
            uf=budget.source_file_uf,
            data_base=budget.monetary_base_date.isoformat(),
            type_system=budget.type_system,
        )
    except PricebookError as exc:
        issues.append(
            ValidationIssue(
                code="PRICEBOOK_UNAVAILABLE",
                severity="CRITICAL",
                entity="Mobilization",
                entity_id=str(budget.pk),
                message=str(exc),
            )
        )

    def transporter(code: str) -> Transporter:
        price = prices.get(code)
        # O transportador pode estar no próprio orçamento.
        own = equipments.get(code)
        return Transporter(
            code=code,
            description=(price.description if price else "") or (own["description"] if own else ""),
            productive_price=(
                price.productive_price if price and price.productive_price is not None
                else (own["productive_price"] if own else None)
            ),
        )

    transporters = tuple(
        transporter(code)
        for code in sorted(transporter_codes, key=lambda code: (code not in calculation.TRANSPORTER_CODES, code))
    )
    by_code = {item.code: item for item in transporters}

    lines = []
    for code, entry in sorted(equipments.items(), key=lambda pair: (pair[1]["description"], pair[0])):
        row = saved.get(code)
        mode = row.mode if row else calculation.default_mode(entry["description"])
        quantity = row.quantity if row else 1
        chosen = None
        if mode == calculation.TRANSPORTED:
            chosen = by_code[(row.transporter_code if row and row.transporter_code else settings.default_transporter_code)]
        cost = calculation.equipment_cost(
            EquipmentInput(
                code=code,
                description=entry["description"],
                productive_price=entry["productive_price"],
                unproductive_price=entry["unproductive_price"],
                quantity=quantity,
                mode=mode,
                transporter_code=chosen.code if chosen else None,
                transporter_price=chosen.productive_price if chosen else None,
            ),
            route,
        )
        if cost.missing_price:
            issues.append(
                ValidationIssue(
                    code="MOBILIZATION_PRICE_MISSING",
                    severity="CRITICAL",
                    entity="MobilizationEquipment",
                    entity_id=code,
                    message=f"{code} ({entry['description']}): falta o {cost.missing_price} no pricebook.",
                )
            )
        lines.append(
            EquipmentLine(
                code=code,
                description=entry["description"],
                productive_price=entry["productive_price"],
                unproductive_price=entry["unproductive_price"],
                composition_codes=tuple(sorted(entry["compositions"])),
                quantity=quantity,
                mode=mode,
                default=row is None,
                transporter=chosen,
                cost=cost,
            )
        )

    moving = [line for line in lines if line.mode != calculation.EXCLUDED and line.quantity]
    if moving and route.total_km == ZERO:
        issues.append(
            ValidationIssue(
                code="MOBILIZATION_WITHOUT_ROUTE",
                severity="WARNING",
                entity="Mobilization",
                entity_id=str(budget.pk),
                message="Informe a distância da base até a obra: sem ela a mobilização fica zerada.",
            )
        )

    complete = not any(issue.severity == "CRITICAL" for issue in issues)

    def total(field: str) -> Decimal | None:
        if not complete:
            return None
        return sum((getattr(line.cost, field) or ZERO for line in lines), ZERO)

    return MobilizationReport(
        settings=settings,
        route=route,
        transporters=transporters,
        equipments=tuple(lines),
        mobilization_cost=total("mobilization_cost"),
        demobilization_cost=total("demobilization_cost"),
        total_cost=total("total_cost"),
        issues=tuple(issues),
        cache=cache_stats,
    )
