"""Frete das cotações do orçamento até a obra (UC-8b), com os serviços externos.

- massa por unidade e composições de transporte de cada material:
  pricebook-engine (buscar-massas-unitarias), na data-base monetária do
  orçamento ou no analítico mais próximo que tenha o material;
- rota sugerida: transportes do orçamento (UC-10), quando a cotação não
  tem distâncias próprias;
- custo unitário de cada composição de transporte (R$/t·km):
  composition-engine (calcular-composicao), na UF, sistema e data-base do
  orçamento, com a estrutura do analítico de onde veio o transporte.

Falhas viram mensagens: a pesquisa de preços sai sem o frete, nunca com erro.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from app.models import Budget
from quotations.domain.delivery import (
    Delivery,
    MaterialTransport,
    RouteSuggestion,
    delivery,
    has_km,
    in_sicro_unit,
    suggest_route,
)
from quotations.domain.sicro import PricebookError
from quotations.models import BudgetQuotation

MAX_WORKERS = 4


def get_unit_masses():
    from quotations.adapters.pricebook_prices import PricebookUnitMassAdapter

    return PricebookUnitMassAdapter()


def get_transport_adapter():
    from transports.adapters.composition_engine import TransportFactorsAdapter

    return TransportFactorsAdapter()


def get_transport_cache():
    from transports.adapters.cache import TransportFactorsCache

    return TransportFactorsCache()


def _suggestions(budget: Budget, codes: set[str], adapter) -> tuple[dict[str, RouteSuggestion], str | None]:
    from transports.application import build_budget_report

    try:
        report, issues = build_budget_report(budget, adapter, get_transport_cache())
    except NotImplementedError:
        raise
    except Exception as exc:  # noqa: BLE001 - vira mensagem
        return {}, f"Rotas dos transportes do orçamento indisponíveis: {exc}"

    uses: dict[str, list] = {code: [] for code in codes}
    for service in report.services:
        for item in service.items:
            if item.item_code in uses and item.route is not None:
                route = item.route
                uses[item.item_code].append((item.mass, route.origin, route.destination, dict(route.km)))
    suggestions = {code: suggestion for code, found in uses.items() if (suggestion := suggest_route(found))}
    critical = [issue.message for issue in issues if issue.severity == "CRITICAL"]
    return suggestions, ("; ".join(critical) if critical else None)


def _prices(budget: Budget, needed: set[tuple[str, str]], calculator) -> tuple[dict[str, Decimal], list[str]]:
    """Custo unitário (R$/t·km) de cada composição de transporte."""

    def calculate(key):
        code, reference = key
        try:
            return code, calculator.calculate(
                source_file_uf=budget.source_file_uf.upper(),
                methodology=budget.methodology,
                type_system=budget.type_system,
                monetary_base_date=budget.monetary_base_date.isoformat(),
                composition_id=code,
                reference_base_date=reference,
                overrides={},
            ).unit_cost, None
        except NotImplementedError:
            raise
        except Exception as exc:  # noqa: BLE001 - vira mensagem
            return code, None, f"Transporte {code}: {exc}"

    prices: dict[str, Decimal] = {}
    errors: list[str] = []
    if not needed:
        return prices, errors
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(needed))) as pool:
        for code, price, error in pool.map(calculate, sorted(needed)):
            if error:
                errors.append(error)
            elif price is not None:
                prices[code] = price
    return prices, errors


def budget_deliveries(
    budget: Budget,
    links: list[BudgetQuotation],
    evaluations: dict,
) -> tuple[dict[int, Delivery], str | None]:
    """Frete e preço posto na obra de cada cotação; e a mensagem do que falhou."""
    if not links:
        return {}, None

    errors: list[str] = []
    codes = {link.material_code_snapshot for link in links}

    try:
        materials: dict[str, MaterialTransport] = get_unit_masses().materials(
            codes, data_base=budget.monetary_base_date.isoformat()
        )
    except PricebookError as exc:
        materials = {}
        errors.append(str(exc))

    adapter = get_transport_adapter()
    suggestions: dict[str, RouteSuggestion] = {}
    without_km = {link.material_code_snapshot for link in links if not has_km(link.km())}
    if without_km:
        suggestions, error = _suggestions(budget, without_km, adapter)
        if error:
            errors.append(error)

    needed: set[tuple[str, str]] = set()
    for link in links:
        km = link.km() if has_km(link.km()) else (
            suggestions[link.material_code_snapshot].km if link.material_code_snapshot in suggestions else {}
        )
        material = materials.get(link.material_code_snapshot)
        if material is None:
            continue
        for via, distance in km.items():
            option = material.transports.get(via)
            if option is not None and (distance or 0) > 0:
                needed.add((option.code, material.data_base))

    prices, price_errors = _prices(budget, needed, adapter)
    errors.extend(price_errors)

    result: dict[int, Delivery] = {}
    for link in links:
        sicro_unit = link.quotation.material.unit
        adjustment = (evaluations.get(link.pk) or (None, None))[0]
        problem = None
        base_price = None
        if not in_sicro_unit(link.unit_snapshot, sicro_unit, link.unit_conversion_factor_snapshot):
            problem = (
                f"Informe a conversão de {link.unit_snapshot} para {sicro_unit} (unidade do SICRO) "
                "para somar o frete ao preço."
            )
        elif adjustment is None or adjustment.adjusted_unit_price is None:
            problem = (
                adjustment.error
                if adjustment is not None and adjustment.error
                else "Sem o preço reajustado até a data-base, não há preço posto na obra."
            )
        else:
            base_price = adjustment.adjusted_unit_price

        result[link.pk] = delivery(
            own_km=link.km(),
            destination=link.destination,
            suggestion=suggestions.get(link.material_code_snapshot),
            sicro_unit=sicro_unit,
            material=materials.get(link.material_code_snapshot),
            prices=prices,
            base_price=base_price,
            base_price_problem=problem,
        )
    return result, ("; ".join(errors) if errors else None)
