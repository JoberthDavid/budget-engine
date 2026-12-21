"""Casos de uso dos transportes do orçamento (UC-10)."""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from django.db import transaction

from app.domain.models import BudgetCalculationRequest, ValidationIssue
from app.models import Budget, BudgetComposition, BudgetService
from transports.domain.report import (
    CompositionInput,
    Route,
    ServiceInput,
    UNIT_COST,
    TransportFactor,
    build_report,
    embedded_unit_costs,
    priced_transports,
    transport_compositions,
)
from transports.models import BudgetTransportConfig, ServiceTransportRoute

MAX_WORKERS = 4

Key = tuple[str, str]


def transport_mode(budget_id) -> str:
    config = BudgetTransportConfig.objects.filter(budget_id=budget_id).first()
    return config.mode if config else BudgetTransportConfig.Mode.EMBEDDED


def stored_services(budget: Budget) -> list[ServiceInput]:
    """Serviços do usuário com as composições principais (as de transporte
    importadas e os serviços de transporte antigos ficam de fora)."""
    return [
        ServiceInput(
            id=service.pk,
            label=service.label,
            code=service.code,
            description=service.description,
            unit=service.unit,
            quantity=service.quantity,
            compositions=tuple(
                CompositionInput(
                    composition_id=item.composition_id,
                    reference_base_date=item.reference_base_date.isoformat(),
                    factor=item.factor,
                    id=item.pk,
                )
                for item in service.compositions.all()
                if item.transport_parent_id is None
            ),
        )
        for service in budget.services.order_by("label").prefetch_related("compositions")
        if not service.generated_transport_code
    ]


def request_services(request: BudgetCalculationRequest, generated: set[str]) -> list[ServiceInput]:
    """Serviços do pedido de cálculo, sem os de transporte gerados."""
    services = []
    for service in request.services:
        if str(service.id) in generated or not str(service.id).isdigit():
            continue
        services.append(
            ServiceInput(
                id=int(service.id),
                label=0,
                code=service.code,
                description=service.description,
                unit=service.unit,
                quantity=service.quantity,
                compositions=tuple(
                    CompositionInput(
                        composition_id=item.composition_id,
                        reference_base_date=item.reference_base_date,
                        factor=item.factor,
                    )
                    for item in service.compositions
                ),
            )
        )
    return services


def stored_routes(service_ids) -> dict[tuple[int, str], Route]:
    return {
        (route.service_id, route.item_code): Route(
            origin=route.origin,
            destination=route.destination,
            supplier_location_id=route.supplier_location_id,
            km={via: route.km(via) for via in ("LN", "RP", "PV", "FO")},
        )
        for route in ServiceTransportRoute.objects.filter(service_id__in=list(service_ids))
    }


def budget_structures_by_base(budget: Budget, bases) -> dict[str, tuple[dict, ...]]:
    """Estruturas do orçamento que valem em cada data-base de referência."""
    from app.api.abc_views import budget_composition_structures
    from app.domain.models import BudgetCalculationRequest

    request = BudgetCalculationRequest(
        budget_id=str(budget.pk),
        project_id=str(budget.project_id),
        source_file_uf="",
        methodology="",
        type_system="",
        monetary_base_date="",
        services=(),
        composition_structures=budget_composition_structures(budget),
    )
    return {base: request.structures_for(base) for base in bases}


def cache_key(key: Key, structures: tuple[dict, ...]) -> Key:
    """Sem estruturas, a chave do SICRO (vale para todos os orçamentos);
    com elas, o código ganha a impressão digital delas."""
    if not structures:
        return key
    digest = hashlib.sha256(
        json.dumps(sorted(structures, key=lambda item: item["generic_item"]), sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    return f"{key[0]}#{digest}", key[1]


def load_factors(
    budget: Budget,
    services: list[ServiceInput],
    port,
    cache=None,
    *,
    refresh: bool = False,
) -> tuple[dict[Key, list[TransportFactor]], list[ValidationIssue]]:
    """Fatores de cada composição distinta; o que falta no cache vai ao engine."""

    keys = sorted(
        {
            (item.composition_id, item.reference_base_date)
            for service in services
            for item in service.compositions
        }
    )
    factors: dict[Key, list[TransportFactor]] = {}
    issues: list[ValidationIssue] = []

    # Estruturas do orçamento (13.2) e composições próprias (UC-19) vão no
    # corpo da consulta; o cache passa a ser por versão delas.
    structures = budget_structures_by_base(budget, {key[1] for key in keys})
    cache_keys = {key: cache_key(key, structures.get(key[1], ())) for key in keys}
    cached = cache.get_many(list(cache_keys.values())) if cache is not None and not refresh else {}
    for key, stored in cache_keys.items():
        if stored in cached:
            factors[key] = cached[stored]

    missing = [key for key in keys if key not in factors]

    def fetch(key: Key):
        try:
            return key, port.transport_factors(
                source_file_uf=budget.source_file_uf.upper(),
                methodology=budget.methodology,
                type_system=budget.type_system,
                monetary_base_date=budget.monetary_base_date.isoformat(),
                composition_id=key[0],
                reference_base_date=key[1],
                **({"compositions": structures[key[1]]} if structures.get(key[1]) else {}),
            ), None
        except NotImplementedError:
            raise
        except Exception as exc:  # noqa: BLE001 - vira issue
            return key, None, exc

    fetched: dict[Key, list[TransportFactor]] = {}
    if missing:
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(missing))) as pool:
            for key, result, error in pool.map(fetch, missing):
                if error is not None:
                    issues.append(
                        ValidationIssue(
                            code="TRANSPORT_FACTORS_ERROR",
                            severity="CRITICAL",
                            entity="CompositionItem",
                            entity_id=key[0],
                            message=(
                                f"Transportes da composição {key[0]} indisponíveis: {error}"
                            ),
                        )
                    )
                else:
                    fetched[key] = result

    if cache is not None and fetched:
        cache.save_many({cache_keys[key]: value for key, value in fetched.items()})
    factors.update(fetched)
    return factors, issues


def build_budget_report(budget: Budget, port, cache=None, *, refresh=False):
    services = stored_services(budget)
    factors, issues = load_factors(budget, services, port, cache, refresh=refresh)
    routes = stored_routes(service.id for service in services)
    report = build_report(services, factors, routes)

    for material in report.materials:
        if material.services_without_route:
            issues.append(
                ValidationIssue(
                    code="TRANSPORT_WITHOUT_ROUTE",
                    severity="WARNING",
                    entity="TransportItem",
                    entity_id=material.item_code,
                    message=(
                        f"{material.item_code} ({material.item_description or 'sem descrição'}) "
                        f"sem distância em {material.services_without_route} de "
                        f"{material.services} serviço(s): o momento desses serviços é zero."
                    ),
                )
            )
    return report, issues


def embedded_transport_costs(
    request: BudgetCalculationRequest,
    port,
    calculator,
    cache=None,
) -> tuple[dict[tuple[str, str, str], Decimal], list[ValidationIssue]]:
    """Custo do transporte por unidade de cada composição (modo EMBEDDED).

    Chave (id do serviço, composição, data-base de referência). Só calcula
    quando o orçamento gravado está no modo EMBEDDED e tem distâncias.
    """

    if not request.budget_id or not str(request.budget_id).isdigit():
        return {}, []
    budget = Budget.objects.filter(pk=int(request.budget_id)).first()
    if budget is None or transport_mode(budget.pk) != BudgetTransportConfig.Mode.EMBEDDED:
        return {}, []

    # Serviços de transporte antigos (um serviço por transporte) não têm
    # transporte embutido; composições de transporte importadas só existem
    # no modo SERVICES.
    generated = {
        str(pk)
        for pk in BudgetService.objects.filter(budget=budget)
        .exclude(generated_transport_code="")
        .values_list("pk", flat=True)
    }
    services = request_services(request, generated)
    routes = stored_routes(service.id for service in services)
    routes = {key: route for key, route in routes.items() if route.total_km > 0}
    if not routes:
        return {}, []

    routed = [s for s in services if any(key[0] == s.id for key in routes)]
    factors, issues = load_factors(budget, routed, port, cache)

    needed = set()
    for service in routed:
        needed |= priced_transports(service, factors, routes)

    prices: dict[Key, Decimal] = {}
    for code, reference in sorted(needed):
        try:
            prices[(code, reference)] = calculator.calculate(
                source_file_uf=request.source_file_uf,
                methodology=request.methodology,
                type_system=request.type_system,
                monetary_base_date=request.monetary_base_date,
                composition_id=code,
                reference_base_date=reference,
                overrides={},
            ).unit_cost
        except NotImplementedError:
            raise
        except Exception as exc:  # noqa: BLE001 - vira issue
            issues.append(
                ValidationIssue(
                    code="TRANSPORT_PRICE_ERROR",
                    severity="CRITICAL",
                    entity="CompositionItem",
                    entity_id=code,
                    message=f"Preço do transporte {code} indisponível: {exc}",
                )
            )

    costs: dict[tuple[str, str, str], Decimal] = {}
    for service in routed:
        for (composition_id, reference), cost in embedded_unit_costs(
            service, factors, routes, prices
        ).items():
            if cost:
                costs[(str(service.id), composition_id, reference)] = cost
    return costs, issues


@transaction.atomic
def remove_transport_compositions(budget: Budget) -> int:
    """Apaga as composições de transporte importadas e os serviços de
    transporte do comportamento antigo (um serviço por transporte)."""
    imported = BudgetComposition.objects.filter(budget=budget, transport_parent__isnull=False)
    count = imported.count()
    imported.delete()

    legacy = BudgetService.objects.filter(budget=budget).exclude(generated_transport_code="")
    count += legacy.count()
    BudgetComposition.objects.filter(service__in=legacy).delete()
    legacy.delete()
    return count


@transaction.atomic
def import_transport_compositions(budget: Budget, port, cache=None) -> tuple[list[BudgetComposition], list]:
    """Composições de transporte no serviço da composição principal (modo
    SERVICES).

    Para cada composição principal com material transportado e rota com
    distância, uma composição por transporte do SICRO, no mesmo serviço,
    com fator = momento por unidade do serviço (t·km) e o BDI da
    principal. A importação anterior é refeita por inteiro.
    """

    services = stored_services(budget)
    routes = stored_routes(service.id for service in services)
    factors, issues = load_factors(budget, services, port, cache)
    if any(issue.severity == "CRITICAL" for issue in issues):
        return [], issues

    remove_transport_compositions(budget)
    parents = {
        item.pk: item
        for item in BudgetComposition.objects.filter(budget=budget, transport_parent__isnull=True)
    }

    created: list[BudgetComposition] = []
    for service in services:
        for item in transport_compositions(service, factors, routes):
            parent = parents[item.parent_id]
            composition = BudgetComposition(
                budget=budget,
                service_id=service.id,
                budget_bdi_id=parent.budget_bdi_id,
                composition_id=item.transport_code,
                unit=item.transport_unit,
                reference_base_date=item.reference_base_date,
                factor=item.factor,
                transport_parent=parent,
            )
            composition.save()
            created.append(composition)
    return created, issues


class EmbeddedTransportCosts:
    """Colaborador do CalculateBudget: custo embutido do modo EMBEDDED."""

    def __init__(self, port, calculator, cache=None):
        self.port = port
        self.calculator = calculator
        self.cache = cache

    @classmethod
    def default(cls) -> "EmbeddedTransportCosts":
        from transports.adapters.cache import TransportFactorsCache
        from transports.adapters.composition_engine import TransportFactorsAdapter

        adapter = TransportFactorsAdapter()
        return cls(adapter, adapter, TransportFactorsCache())

    def __call__(self, request: BudgetCalculationRequest):
        return embedded_transport_costs(request, self.port, self.calculator, self.cache)


class CompositionNotInBudget(LookupError):
    pass


def composition_transport_detail(
    budget: Budget,
    composition_id: str,
    *,
    service_id: int | None = None,
    reference_base_date: str | None = None,
    port,
    cache=None,
) -> dict:
    """Transporte de uma composição do orçamento (detalhe da composição).

    Para cada item transportado (todos os níveis) e via: fator (t por
    unidade da composição), km da rota do serviço, composição de transporte
    do SICRO, preço dela (R$/t·km) e custo por unidade da composição. É a
    conta do modo EMBEDDED (embedded_unit_costs), linha a linha. Sem
    service_id, vale o primeiro serviço que tem a composição.
    """

    services = stored_services(budget)
    chosen = None
    for service in services:
        if service_id is not None and service.id != service_id:
            continue
        for item in service.compositions:
            if item.composition_id != composition_id:
                continue
            if reference_base_date and item.reference_base_date != reference_base_date:
                continue
            chosen = (service, item)
            break
        if chosen:
            break
    if chosen is None:
        raise CompositionNotInBudget(composition_id)

    service, item = chosen
    single = ServiceInput(
        id=service.id,
        label=service.label,
        code=service.code,
        description=service.description,
        unit=service.unit,
        quantity=service.quantity,
        compositions=(item,),
    )
    key = (item.composition_id, item.reference_base_date)
    factors, issues = load_factors(budget, [single], port, cache)
    routes = stored_routes([service.id])

    prices: dict[Key, Decimal] = {}
    for code, reference in sorted(priced_transports(single, factors, routes)):
        try:
            prices[(code, reference)] = port.calculate(
                source_file_uf=budget.source_file_uf.upper(),
                methodology=budget.methodology,
                type_system=budget.type_system,
                monetary_base_date=budget.monetary_base_date.isoformat(),
                composition_id=code,
                reference_base_date=reference,
                overrides={},
            ).unit_cost
        except NotImplementedError:
            raise
        except Exception as exc:  # noqa: BLE001 - vira issue
            issues.append(
                ValidationIssue(
                    code="TRANSPORT_PRICE_ERROR",
                    severity="CRITICAL",
                    entity="CompositionItem",
                    entity_id=code,
                    message=f"Preço do transporte {code} indisponível: {exc}",
                )
            )

    lines = []
    total = Decimal(0)
    for tf in factors.get(key, []):
        route = routes.get((service.id, tf.item_code))
        km = route.distance(tf.via) if route else Decimal(0)
        price = prices.get((tf.transport_code, item.reference_base_date)) if km > 0 else None
        cost = (tf.factor * km * price).quantize(UNIT_COST) if price is not None else None
        if cost is not None:
            total += cost
        lines.append(
            {
                "item_code": tf.item_code,
                "item_description": tf.item_description,
                "item_unit": tf.item_unit,
                "via": tf.via,
                "factor": tf.factor,
                "km": km,
                "transport_code": tf.transport_code,
                "transport_description": tf.transport_description,
                "transport_unit": tf.transport_unit,
                "transport_unit_cost": price,
                "cost": cost,
                "has_route": route is not None and route.total_km > 0,
            }
        )

    return {
        "mode": transport_mode(budget.pk),
        "service": {"id": service.id, "code": service.code, "description": service.description},
        "composition_id": item.composition_id,
        "reference_base_date": item.reference_base_date,
        "lines": lines,
        "transport_unit_cost": total.quantize(UNIT_COST),
        "issues": issues,
    }
