"""Materiais asfálticos do orçamento (UC-11), com os serviços externos.

O cálculo é por produto da ANP: os produtos vinculados aos materiais do
SICRO no orçamento (app anp, vínculo feito pelo usuário).

- origens (refinarias e distribuidoras), preços da ANP por produto (R$/t)
  e ICMS por UF: pricebook-engine;
- reajuste (Portaria DNIT 1977/2017): aquisição pelo índice setorial do
  produto (CAP, ADP ou emulsão) do mês da ANP até a data-base; transporte
  pelo índice de Pavimentação de 07/2014 até a data-base. Séries do
  pricebook-engine, escolhidas no orçamento ou achadas pelo nome;
- ICMS pela hipótese do orçamento (domain.ICMS_REGIMES), lida no grafo
  origem → destino do pricebook-engine: obra (interna da UF da obra, com
  DIFAL), usina (interestadual) ou interna da UF da origem (DNIT); a UF da
  obra é destination_uf da configuração ou, vazia, a do orçamento;
- PIS e COFINS do orçamento (somados ao ICMS);
- BDI: o vínculo BudgetBDI escolhido (diferenciado), calculado pelas parcelas;
- frete: equação tarifária da portaria pelos km de cada natureza de via e
  o pedágio da rota.

Falhas dos serviços viram mensagens; a tela sai com o que foi possível.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.models import Budget
from anp.application import budget_links, unit_in_tons
from asphalt.domain import (
    icms_choice,
    FAMILY_NAMES,
    FAMILY_SERIES,
    FREIGHT_BASE_MONTH,
    MIN_ORIGINS,
    PORTARIA,
    TRANSPORT_SERIES,
    VIAS,
    LinkedMaterial,
    Material,
    Origin,
    OriginRecord,
    OriginResult,
    Product,
    ProductResult,
    adopt,
    origin_result,
    plain,
    portaria_origin_error,
)
from asphalt.models import AsphaltBudgetConfig, AsphaltOriginRoute
from quotations.domain.adjustment import (
    IndexSeries,
    adjust,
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
    # Cálculo por produto da ANP e os materiais do SICRO vinculados.
    products: list[ProductResult]
    materials: list[LinkedMaterial]
    bdi: BdiInfo | None
    messages: list[str] = field(default_factory=list)
    # Séries do reajuste: da aquisição por família (CAP, ADP, EMULSAO) e do transporte.
    acquisition_series: dict[str, IndexSeries] = field(default_factory=dict)
    transport_series: IndexSeries | None = None
    transport_factor: Decimal | None = None
    # UF da obra no grafo do ICMS.
    destination_uf: str = ""


def destination_uf(budget: Budget, config: AsphaltBudgetConfig) -> str:
    """UF da obra no grafo do ICMS: a da configuração ou, vazia, a do orçamento."""
    return (config.destination_uf or budget.source_file_uf or "").upper()


logger = logging.getLogger(__name__)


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
                material_codes=record.material_codes,
                km=route.km() if route else {via: Decimal(0) for via in VIAS},
                kind=record.kind,
                latitude=record.latitude,
                longitude=record.longitude,
                toll=route.toll if route else Decimal(0),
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


def pick_series(series: list[IndexSeries], name: str, months: list[date], chosen_id: int | None) -> IndexSeries:
    """A série escolhida no orçamento; sem ela, a de mesmo nome (sem acento)
    que cobre os meses (base até o primeiro mês, não descontinuada antes do
    último), a de base mais recente."""
    if chosen_id is not None:
        chosen = next((item for item in series if item.id == chosen_id), None)
        if chosen is None:
            raise ValueError(f"Série de índice {chosen_id} não encontrada no pricebook-engine.")
        return chosen
    named = [item for item in series if plain(item.name) == name]
    if not named:
        raise ValueError(f"A série {name.title()} não está cadastrada no pricebook-engine.")
    first, last = min(months), max(months)
    covering = [
        item for item in named
        if item.base_date <= first and (item.discontinued_after is None or item.discontinued_after >= last)
    ]
    return max(covering or named, key=lambda item: item.base_date)


def _factors(port, series: IndexSeries, months: set[date], target: date) -> dict[date, tuple]:
    """(fator, erro) do reajuste de cada mês até a data-base."""
    values = port.values(series.id, sorted(months | {target}))
    factors = {}
    for month in months:
        result = adjust(Decimal(1), month, target, series, values)
        factors[month] = (result.factor, result.error)
    return factors


def transport_reference(budget: Budget) -> str:
    """Data-base de referência das composições de transporte escolhidas no
    orçamento: a mais recente das composições do orçamento, ou o mês da
    data-base monetária."""
    latest = budget.compositions.order_by("-reference_base_date").values_list("reference_base_date", flat=True).first()
    return (latest or first_of_month(budget.monetary_base_date)).isoformat()


def build_report(budget: Budget) -> AsphaltReport:
    config = get_config(budget)
    target = first_of_month(budget.monetary_base_date)
    messages: list[str] = []
    report = AsphaltReport(
        budget=budget, config=config, target=target, origins=[], products=[],
        materials=[], bdi=_bdi(budget, config, messages), messages=messages,
        destination_uf=destination_uf(budget, config),
    )

    links = budget_links(budget)
    products: dict[int, Product] = {}
    codes_of: dict[int, list[str]] = {}
    for link in links:
        products.setdefault(link.anp_product_id, Product(link.anp_product_id, link.anp_product_name))
        codes_of.setdefault(link.anp_product_id, []).append(link.sicro_code)
    if not links:
        messages.append(
            "Vincule os materiais asfálticos do SICRO aos produtos da ANP (seção Vínculo SICRO → ANP): "
            "o cálculo é feito pelos produtos da ANP vinculados."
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
        graph = port.icms_graph()
    except PricebookError as exc:
        messages.append(str(exc))
        graph = {}
    icms = {
        origin.uf: icms_choice(config.icms_regime, origin.uf, report.destination_uf, graph) for origin in origins
    }

    anp: dict[str, dict] = {}
    if products:
        ufs = sorted({origin.uf for origin in origins})
        # Todas as UFs de origem em duas consultas; sem isso (porto antigo
        # ou erro), uma UF por vez, como antes.
        prices_many = getattr(port, "prices_many", None)
        if prices_many is not None:
            try:
                anp = prices_many(ufs, target)
            except PricebookError:
                anp = {}
        for uf in ufs:
            if uf in anp:
                continue
            try:
                anp[uf] = port.prices(uf, target)
            except PricebookError as exc:
                messages.append(f"{uf}: {exc}")
                anp[uf] = {}

    # Reajuste: aquisição pelo índice setorial de cada família, do mês do
    # preço da ANP até a data-base; transporte pelo de Pavimentação, de
    # 07/2014 até a data-base (Portaria DNIT 1977/2017).
    chosen = {"CAP": config.index_cap_id, "ADP": config.index_adp_id, "EMULSAO": config.index_emulsion_id}
    months_of: dict[str, set[date]] = {}
    for product in products.values():
        for prices in anp.values():
            if product.id in prices:
                months_of.setdefault(product.family, set()).add(prices[product.id].month)
    factors: dict[tuple[str, date], tuple[Decimal | None, str | None]] = {}
    family_errors: dict[str, str] = {}
    transport_adjustment: tuple[Decimal | None, str | None] = (None, None)
    if products:
        try:
            index_port = get_adjustment_indexes()
            all_series = index_port.series()
        except PricebookError as exc:
            messages.append(str(exc))
            all_series = None
            transport_adjustment = (None, str(exc))
            family_errors = {family: str(exc) for family in FAMILY_SERIES}
        if all_series is not None:
            for family, months in months_of.items():
                try:
                    series = pick_series(all_series, FAMILY_SERIES[family], sorted(months | {target}), chosen[family])
                    report.acquisition_series[family] = series
                    for month, value in _factors(index_port, series, months, target).items():
                        factors[(family, month)] = value
                except (PricebookError, ValueError) as exc:
                    family_errors[family] = str(exc)
                    messages.append(f"Reajuste de {FAMILY_NAMES[family]}: {exc}")
            if any(origin.has_km() for origin in origins):
                try:
                    series = pick_series(
                        all_series, TRANSPORT_SERIES, [FREIGHT_BASE_MONTH, target], config.index_transport_id
                    )
                    report.transport_series = series
                    transport_adjustment = _factors(index_port, series, {FREIGHT_BASE_MONTH}, target)[
                        FREIGHT_BASE_MONTH
                    ]
                    report.transport_factor = transport_adjustment[0]
                    if transport_adjustment[0] is None:
                        messages.append(f"Reajuste do transporte: {transport_adjustment[1]}")
                except (PricebookError, ValueError) as exc:
                    transport_adjustment = (None, str(exc))
                    messages.append(f"Reajuste do transporte: {exc}")

    results: dict[int, ProductResult] = {}
    for product in sorted(products.values(), key=lambda item: item.name):
        codes = tuple(codes_of[product.id])
        origin_results = []
        for origin in origins:
            if not origin.supplies_any(codes):
                continue
            price = anp.get(origin.uf, {}).get(product.id)
            adjustment = (None, None)
            if price is not None:
                adjustment = factors.get((product.family, price.month), (None, family_errors.get(product.family)))
            choice = icms[origin.uf]
            item = origin_result(
                origin=origin,
                icms=choice.rate,
                icms_route=choice.route,
                anp=price,
                adjustment=adjustment,
                target=target,
                bdi_factor=report.bdi.factor if report.bdi else None,
                pis=config.pis_percent,
                cofins=config.cofins_percent,
                freight_adjustment=transport_adjustment,
                origin_error=portaria_origin_error(origin, product),
            )
            item.icms_interstate, item.icms_difal = choice.interstate, choice.difal
            origin_results.append(item)
        adopt(origin_results)
        series = report.acquisition_series.get(product.family)
        results[product.id] = ProductResult(
            product=product, origins=origin_results, sicro_codes=codes, index_name=series.label if series else None
        )
        compared = results[product.id].compared
        if origins and compared < MIN_ORIGINS:
            messages.append(
                f"{product.name}: o estudo comparativo tem {compared} origem(ns) com preço posto na obra; a "
                f"{PORTARIA} (art. 5º) pede pelo menos {MIN_ORIGINS}, as mais próximas da obra."
            )
    report.products = list(results.values())
    report.materials = [
        LinkedMaterial(
            material=Material(link.sicro_code, link.sicro_description, link.sicro_unit),
            product=products[link.anp_product_id],
            result=results[link.anp_product_id],
        )
        for link in links
    ]

    missing_icms = sorted({choice.route for choice in icms.values() if graph and choice.rate is None})
    if missing_icms and products:
        messages.append("Sem alíquota de ICMS no pricebook-engine para: " + ", ".join(missing_icms) + ".")
    return report


@dataclass
class CompositionPrice:
    """Preço nas composições do orçamento, sem BDI (a composição aplica o
    dela, o diferenciado): a aquisição (ANP reajustada ÷ (1 − ICMS − PIS −
    COFINS), na unidade do SICRO) ou o transporte (frete da portaria ÷
    (1 − ICMS), R$/t)."""

    code: str
    price: Decimal | None
    origin_name: str | None = None
    error: str | None = None


def _reasons(result: ProductResult, fallback: str) -> str:
    reasons = sorted({item.error for item in result.origins if item.error})
    if not reasons:
        return fallback
    if len(reasons) == 1:
        return reasons[0]
    return f"{reasons[0]} (e mais {len(reasons) - 1} origem(ns) sem preço)"


def composition_price(linked: LinkedMaterial) -> CompositionPrice:
    """Aquisição do material do SICRO pelo produto da ANP vinculado: na
    origem adotada (menor preço posto na obra); sem rota cadastrada, a de
    menor aquisição entre as que servem (art. 4º). Convertida de R$/t para a
    unidade do SICRO."""
    code = linked.material.code
    result = linked.result
    factor = unit_in_tons(linked.material.unit)
    if factor is None:
        return CompositionPrice(
            code, None, error=f"unidade {linked.material.unit or '(vazia)'} do SICRO sem conversão do preço da ANP (R$/t)"
        )
    priced = [item for item in result.origins if item.acquisition_price is not None and item.eligible]
    if not priced:
        return CompositionPrice(code, None, error=_reasons(result, "nenhuma origem com preço da ANP e ICMS"))
    adopted = result.adopted
    chosen = adopted if adopted in priced else min(priced, key=lambda item: (item.acquisition_price, item.origin.id))
    price = (chosen.acquisition_price * factor).quantize(Decimal("0.0001"))
    return CompositionPrice(code, price, chosen.origin.name)


def freight_origin(result: ProductResult, origin_id: int | None = None) -> OriginResult | None:
    """A origem do transporte: a gravada na composição, se ainda tem frete;
    senão a adotada; senão a de menor frete entre as que servem."""
    with_freight = [item for item in result.origins if item.freight_price is not None and item.eligible]
    if origin_id is not None:
        same = next((item for item in with_freight if item.origin.id == origin_id), None)
        if same is not None:
            return same
    if result.adopted is not None and result.adopted in with_freight:
        return result.adopted
    return min(with_freight, key=lambda item: (item.freight_price, item.origin.id), default=None)


def freight_price(linked: LinkedMaterial, origin_id: int | None = None) -> CompositionPrice:
    """Transporte (R$/t, com ICMS e sem BDI) do material pela portaria."""
    origin = freight_origin(linked.result, origin_id)
    if origin is None:
        return CompositionPrice(linked.material.code, None, error=_reasons(linked.result, "nenhuma origem com frete"))
    return CompositionPrice(linked.material.code, origin.freight_price, origin.origin.name)


CACHE = "_asphalt_report"


def cached_report(budget: Budget) -> AsphaltReport:
    """O relatório uma vez por cálculo do orçamento (substituições e frete
    das composições de transporte usam o mesmo); forget_report limpa."""
    report = getattr(budget, CACHE, None)
    if report is None:
        report = build_report(budget)
        setattr(budget, CACHE, report)
    return report


def forget_report(budget: Budget) -> None:
    if hasattr(budget, CACHE):
        delattr(budget, CACHE)


def composition_prices(budget: Budget) -> tuple[dict[str, CompositionPrice], list[str]]:
    """Preço de composição de cada material asfáltico do SICRO vinculado a produto da ANP."""
    report = cached_report(budget)
    return {item.material.code: composition_price(item) for item in report.materials}, report.messages


def freight_values(budget: Budget) -> tuple[dict[str, Decimal], list[tuple[str, str]]]:
    """Preço (R$/t) do insumo de frete de cada composição de transporte
    criada na tela: o transporte da portaria da origem adotada agora (menor
    preço posto na obra), recalculado. Sem preço, vira aviso (e o item fica
    sem valor)."""
    from asphalt.models import AsphaltComposition

    records = list(
        AsphaltComposition.objects.filter(budget=budget, freight_item__isnull=False).select_related("freight_item")
    )
    if not records:
        return {}, []
    try:
        report = cached_report(budget)
    except PricebookError as exc:
        return {}, [(row.freight_item.code, f"{row.freight_item.code}: frete sem preço ({exc}).") for row in records]
    except Exception:  # noqa: BLE001 - um erro dos asfálticos não derruba o cálculo do orçamento
        logger.exception("Frete dos materiais asfálticos do orçamento %s", budget.pk)
        return {}, [
            (row.freight_item.code, f"{row.freight_item.code}: frete sem preço (erro no cálculo dos materiais "
                                    "asfálticos; veja o log do budget-engine).")
            for row in records
        ]
    linked = {item.material.code: item for item in report.materials}
    values: dict[str, Decimal] = {}
    issues: list[tuple[str, str]] = []
    for row in records:
        code = row.freight_item.code
        item = linked.get(row.material_code)
        if item is None:
            issues.append((code, f"{code}: {row.material_code} não está mais vinculado a um produto da ANP."))
            continue
        price = freight_price(item)
        if price.price is None:
            issues.append((code, f"{code}: frete de {row.material_code} sem preço ({price.error})."))
            continue
        values[code] = price.price
    return values, issues
