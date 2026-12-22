"""Materiais asfálticos do orçamento (UC-11), com os serviços externos.

- origens (refinarias e distribuidoras), materiais, preços da ANP (R$/t)
  e ICMS por UF: pricebook-engine;
- reajuste do mês do preço da ANP até a data-base: série do orçamento
  (IGP-DI quando não escolhida), como nas cotações (UC-8);
- BDI: o vínculo BudgetBDI escolhido, calculado pelas parcelas;
- frete: o do UC-8b, transportes do SICRO de cada material por via
  (pricebook-engine) e custo unitário de cada transporte (composition-engine).

Falhas dos serviços viram mensagens; a tela sai com o que foi possível.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.models import Budget
from asphalt.domain import (
    AnpPrice,
    VIA_NAMES,
    VIAS,
    Material,
    MaterialFreight,
    MaterialResult,
    Origin,
    OriginRecord,
    Transport,
    adopt,
    origin_result,
    taxed,
)
from asphalt.models import AsphaltBudgetConfig, AsphaltOriginRoute
from quotations.domain.adjustment import (
    IndexSeries,
    adjust,
    default_series,
    first_of_month,
)
from quotations.domain.sicro import PricebookError


def get_asphalt_prices():
    from asphalt.adapters import PricebookAsphaltAdapter

    return PricebookAsphaltAdapter()


def get_adjustment_indexes():
    from quotations.adapters.pricebook_prices import PricebookAdjustmentIndexAdapter

    return PricebookAdjustmentIndexAdapter()


def get_bdi_provider():
    from app.adapters.bdi_provider import DjangoBDIProvider

    return DjangoBDIProvider()


@dataclass
class BdiInfo:
    budget_bdi_id: int
    name: str
    factor: Decimal
    percent: Decimal


@dataclass
class AsphaltReport:
    budget: Budget
    config: AsphaltBudgetConfig
    target: date
    origins: list[Origin]
    materials: list[MaterialResult]
    bdi: BdiInfo | None
    series: IndexSeries | None
    messages: list[str] = field(default_factory=list)
    # Transporte escolhido no orçamento por via e a data-base dele.
    transports: dict[str, Transport] = field(default_factory=dict)
    transport_reference: str | None = None


def get_config(budget: Budget) -> AsphaltBudgetConfig:
    config, _ = AsphaltBudgetConfig.objects.get_or_create(budget=budget)
    return config


def budget_origins(budget: Budget, records: list[OriginRecord], messages: list[str]) -> list[Origin]:
    """Origens ativas do pricebook-engine, e as inativas que já têm km neste orçamento."""
    routes = {route.origin_id: route for route in AsphaltOriginRoute.objects.filter(budget=budget)}
    result = []
    for record in sorted(records, key=lambda item: (item.uf, item.municipality, item.name)):
        route = routes.get(record.id)
        if not record.active and route is None:
            continue
        result.append(
            Origin(
                id=record.id,
                name=record.name,
                municipality=record.municipality,
                uf=record.uf,
                product_ids=record.product_ids,
                km=route.km() if route else {via: Decimal(0) for via in VIAS},
                kind=record.kind,
                latitude=record.latitude,
                longitude=record.longitude,
            )
        )
    known = {record.id for record in records}
    missing = sorted(set(routes) - known)
    if missing:
        messages.append(
            "Distâncias gravadas para origens que não existem mais no pricebook-engine: "
            + ", ".join(map(str, missing)) + "."
        )
    return result


def _bdi(budget: Budget, config: AsphaltBudgetConfig, messages: list[str]) -> BdiInfo | None:
    if config.budget_bdi_id is None:
        messages.append("Escolha o BDI dos materiais asfálticos (tabela de BDI do orçamento).")
        return None
    try:
        factor = get_bdi_provider().factor(budget_id=str(budget.pk), budget_bdi_id=str(config.budget_bdi_id))
    except Exception as exc:  # noqa: BLE001 - vira mensagem
        messages.append(str(exc))
        return None
    return BdiInfo(
        budget_bdi_id=config.budget_bdi_id,
        name=factor.name,
        factor=factor.pv_over_cd,
        percent=factor.bdi_over_cd,
    )


def _series(index_id: int | None, port) -> IndexSeries:
    series = port.series()
    if index_id is None:
        chosen = default_series(series)
        if chosen is None:
            raise ValueError("A série padrão de reajuste (IGP-DI) não está cadastrada no pricebook-engine.")
        return chosen
    chosen = next((item for item in series if item.id == index_id), None)
    if chosen is None:
        raise ValueError(f"Série de índice {index_id} não encontrada no pricebook-engine.")
    return chosen


def transport_reference(budget: Budget) -> str:
    """Data-base de referência das composições de transporte escolhidas no
    orçamento: a mais recente das composições do orçamento, ou o mês da
    data-base monetária."""
    latest = budget.compositions.order_by("-reference_base_date").values_list("reference_base_date", flat=True).first()
    return (latest or first_of_month(budget.monetary_base_date)).isoformat()


def chosen_transports(budget: Budget, config: AsphaltBudgetConfig, messages: list[str]) -> tuple[dict, str]:
    """Transporte por via escolhido no orçamento, com a descrição do SICRO."""
    from input_values.structures import get_composition_source

    codes = config.transports()
    reference = transport_reference(budget)
    if not codes:
        return {}, reference
    try:
        found = get_composition_source().structures(sorted(set(codes.values())), reference)
    except PricebookError as exc:
        messages.append(str(exc))
        found = {}
    chosen = {}
    for via, code in codes.items():
        data = found.get(code)
        if data is None:
            messages.append(
                f"Transporte {code} ({VIA_NAMES[via]}) não encontrado no SICRO na data-base {reference[:7]}."
            )
            continue
        chosen[via] = Transport(via=via, code=code, description=str(data.get("generic_description") or ""))
    return chosen, reference


def _freight(
    budget: Budget,
    materials_list,
    origins: list[Origin],
    messages: list[str],
    chosen: dict[str, Transport],
    reference: str,
):
    """Massas, transportes por via e custo unitário de cada transporte (UC-8b).

    O transporte escolhido no orçamento vale no lugar do que o SICRO usa
    para o material; o material que o SICRO não transporta (o asfalto, em
    geral) fica só com o escolhido, com massa de 1 t por t."""
    from quotations.delivery_service import (
        _prices,
        get_transport_adapter,
        get_unit_masses,
    )

    codes = {material.code for material in materials_list}
    if not codes:
        return {}, {}
    try:
        materials = get_unit_masses().materials(codes, data_base=budget.monetary_base_date.isoformat())
    except PricebookError as exc:
        messages.append(str(exc))
        materials = {}

    freight: dict[str, MaterialFreight] = {}
    needed: set[tuple[str, str]] = set()
    vias = {via for origin in origins for via in VIAS if (origin.km.get(via) or 0) > 0}
    for material in materials_list:
        sicro = materials.get(material.code)
        if sicro is None and material.unit.strip().lower() != "t":
            # Sem massa do SICRO só dá para o material medido em t.
            continue
        transports = {
            via: Transport(via=via, code=option.code, description=option.description)
            for via, option in (sicro.transports.items() if sicro else ())
        }
        transports.update(chosen)
        freight[material.code] = MaterialFreight(
            mass_per_unit=sicro.mass_per_unit if sicro else Decimal(1),
            transports=transports,
        )
        for via, transport in transports.items():
            if via not in vias:
                continue
            base = reference if via in chosen else sicro.data_base
            needed.add((transport.code, base))
    prices, errors = _prices(budget, needed, get_transport_adapter())
    messages.extend(errors)
    return freight, prices


def build_report(budget: Budget) -> AsphaltReport:
    config = get_config(budget)
    target = first_of_month(budget.monetary_base_date)
    messages: list[str] = []
    report = AsphaltReport(
        budget=budget, config=config, target=target, origins=[],
        materials=[], bdi=_bdi(budget, config, messages), series=None, messages=messages,
    )

    # A lista vem dos insumos MA usados nas composições deste orçamento;
    # o produto ANP associado é escolhido e salvo por orçamento.
    from app.api.abc_views import (
        budget_calculation_request,
        get_composition_inputs,
        get_composition_inputs_cache,
    )
    from app.application.abc_inputs import value_compositions

    request = budget_calculation_request(budget, include_input_values=False)
    valued, valuation_issues, _ = value_compositions(
        request, get_composition_inputs(), get_composition_inputs_cache()
    )
    messages.extend(issue.message for issue in valuation_issues)
    material_rows: dict[str, tuple[str, str]] = {}
    for composition in valued.values():
        for item in composition.inputs:
            if item.group == "MA":
                material_rows.setdefault(item.code, (item.description, item.unit))

    materials = []
    for code, (description, unit) in sorted(material_rows.items()):
        mapping = config.material_products.get(code) or {}
        try:
            product_id = int(mapping["product_id"]) if mapping.get("product_id") else None
        except (TypeError, ValueError):
            product_id = None
        materials.append(
            Material(
                code=code,
                description=description,
                unit=unit,
                anp_product_id=product_id,
                anp_product_name=mapping.get("product_name"),
            )
        )

    port = get_asphalt_prices()
    try:
        origins = budget_origins(budget, port.origins(), messages)
    except PricebookError as exc:
        messages.append(str(exc))
        return report
    report.origins = origins
    if not origins:
        messages.append(
            "Cadastre as refinarias e distribuidoras no admin do pricebook-engine "
            "(Origens: refinarias e distribuidoras), uma a uma ou pelo botão "
            "Importar shapefile (.zip da ANP)."
        )

    try:
        icms = port.icms()
    except PricebookError as exc:
        messages.append(str(exc))
        icms = {}

    anp: dict[str, dict] = {}
    for uf in sorted({origin.uf for origin in origins}):
        try:
            anp[uf] = port.prices(uf, target)
        except PricebookError as exc:
            messages.append(f"{uf}: {exc}")
            anp[uf] = {}

    # Reajuste do mês de cada preço até a data-base.
    factors: dict[date, tuple[Decimal | None, str | None]] = {}
    months = {price.month for prices in anp.values() for price in prices.values()}
    if months:
        try:
            index_port = get_adjustment_indexes()
            report.series = _series(config.adjustment_index_id, index_port)
            values = index_port.values(report.series.id, sorted(months | {target}))
            for month in months:
                result = adjust(Decimal(1), month, target, report.series, values)
                factors[month] = (result.factor, result.error)
        except (PricebookError, ValueError) as exc:
            messages.append(str(exc))
            factors = {month: (None, str(exc)) for month in months}

    report.transports, report.transport_reference = chosen_transports(budget, config, messages)
    freight, transport_prices = _freight(
        budget, materials, origins, messages, report.transports, report.transport_reference
    )

    for material in materials:
        results = []
        for origin in origins:
            if material.anp_product_id is not None and not origin.supplies(material.anp_product_id):
                continue
            price = anp.get(origin.uf, {}).get(material.anp_product_id) if material.anp_product_id is not None else None
            if price is not None:
                unit_factor = {"t": Decimal("1000"), "kg": Decimal("1")}.get(material.unit.strip().lower())
                if unit_factor is not None:
                    price = AnpPrice(price.month, price.price * unit_factor, price.locality)
            results.append(
                origin_result(
                    material=material,
                    origin=origin,
                    icms=icms.get(origin.uf),
                    anp=price,
                    adjustment=factors.get(price.month, (None, None)) if price else (None, None),
                    target=target,
                    bdi_factor=report.bdi.factor if report.bdi else None,
                    freight_data=freight.get(material.code),
                    prices=transport_prices,
                )
            )
        adopt(results)
        report.materials.append(MaterialResult(material=material, origins=results))

    missing_icms = sorted({origin.uf for origin in origins if icms and icms.get(origin.uf) is None})
    if missing_icms:
        messages.append(
            "Sem alíquota de ICMS no pricebook-engine para: " + ", ".join(missing_icms) + "."
        )
    return report


@dataclass
class CompositionPrice:
    """Preço do material asfáltico nas composições do orçamento: ANP
    reajustada até a data-base com ICMS por dentro, sem BDI e sem frete (a
    composição aplica o BDI dela e tem o transporte do material)."""

    code: str
    price: Decimal | None
    origin_name: str | None = None
    error: str | None = None


def composition_price(result: MaterialResult) -> CompositionPrice:
    """Origem adotada (menor preço posto na obra); sem rota cadastrada, a de
    menor ANP + ICMS."""
    code = result.material.code
    priced = [
        item for item in result.origins
        if item.adjusted_price is not None and item.icms is not None
    ]
    if not priced:
        reasons = sorted({item.error for item in result.origins if item.error})
        if not reasons:
            error = "nenhuma origem com preço da ANP e ICMS"
        elif len(reasons) == 1:
            error = reasons[0]
        else:
            error = f"{reasons[0]} (e mais {len(reasons) - 1} origem(ns) sem preço)"
        return CompositionPrice(code, None, error=error)
    adopted = result.adopted
    chosen = adopted if adopted in priced else min(
        priced, key=lambda item: (taxed(item.adjusted_price, item.icms, Decimal(1)), item.origin.id)
    )
    return CompositionPrice(code, taxed(chosen.adjusted_price, chosen.icms, Decimal(1)), chosen.origin.name)


def composition_prices(budget: Budget) -> tuple[dict[str, CompositionPrice], list[str]]:
    """Preço de composição de cada material asfáltico (por código SICRO)."""
    report = build_report(budget)
    return {item.material.code: composition_price(item) for item in report.materials}, report.messages
