"""Curva ABC dos insumos de um orçamento (UC-07).

Cada composição do orçamento é explodida e valorizada no composition-engine
(insumos por unidade da composição). A quantidade da composição no
orçamento é a quantidade do serviço × fator; os insumos de todas as
composições são somados por código e a curva é feita por grupo:

    MA  materiais
    MO  mão de obra
    EQ  equipamentos

A curva usa o custo direto, sem BDI. O FIC das composições incide sobre o
custo de execução e não pertence a nenhum insumo: vem à parte, para
conciliar a soma dos insumos com o custo direto do orçamento.

A valorização de uma composição não depende da quantidade no orçamento:
ela é guardada em cache pela composição no seu contexto (UF, metodologia,
sistema, data-bases). Só o que falta no cache vai ao composition-engine;
mudar quantidades ou fatores refaz apenas a soma.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal

from app.application.abc_curve import (
    DEFAULT_A_LIMIT,
    DEFAULT_B_LIMIT,
    HUNDRED,
    PERCENT,
    QUANTITY,
    CENTS,
    classify,
)
from app.domain.models import BudgetCalculationRequest, ValidationIssue
from app.ports.composition_calculator import (
    CompositionInputsCachePort,
    CompositionInputsKey,
    CompositionInputsPort,
    ValuedComposition,
)

GROUPS = ("MA", "MO", "EQ")

# Chamadas simultâneas ao composition-engine, uma por composição distinta.
MAX_WORKERS = 4

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AbcInputItem:
    order: int
    group: str
    code: str
    description: str
    unit: str
    # Soma no orçamento; para equipamentos, horas produtivas + improdutivas.
    quantity: Decimal
    unit_price: Decimal | None
    productive_quantity: Decimal | None
    unproductive_quantity: Decimal | None
    productive_price: Decimal | None
    unproductive_price: Decimal | None
    total_cost: Decimal
    participation: Decimal
    accumulated_participation: Decimal
    classification: str
    composition_codes: tuple[str, ...]


@dataclass(frozen=True)
class AbcInputClass:
    classification: str
    count: int
    total_cost: Decimal
    participation: Decimal


@dataclass(frozen=True)
class AbcInputGroupCurve:
    group: str
    total_cost: Decimal
    items: tuple[AbcInputItem, ...]
    classes: tuple[AbcInputClass, ...]


@dataclass(frozen=True)
class AbcInputsResult:
    a_limit: Decimal
    b_limit: Decimal
    # Custo direto das composições (custo unitário × quantidade).
    compositions_cost: Decimal
    # Soma dos insumos dos três grupos.
    inputs_cost: Decimal
    fic_cost: Decimal
    # compositions_cost - inputs_cost - fic_cost: arredondamentos.
    rounding: Decimal
    groups: tuple[AbcInputGroupCurve, ...]
    # De onde vem a diferença: (composição, valor), as maiores primeiro.
    rounding_by_composition: tuple[tuple[str, Decimal], ...] = ()


@dataclass(frozen=True)
class CacheStats:
    # Composições distintas lidas do cache e calculadas agora.
    hits: int
    misses: int
    # O pedido ignorou o cache (recalcular).
    refreshed: bool


def value_compositions(
    request: BudgetCalculationRequest,
    port: CompositionInputsPort,
    cache: CompositionInputsCachePort | None = None,
    *,
    refresh: bool = False,
) -> tuple[dict[tuple[str, str], ValuedComposition], list[ValidationIssue], CacheStats]:
    """Valoriza cada composição distinta (código e data-base) uma vez.

    Com cache, lê de uma vez o que já foi calculado e só chama o
    composition-engine para o resto; o que foi calculado é gravado. Com
    refresh, recalcula tudo e regrava. Erros não vão para o cache.
    """

    keys = sorted(
        {
            (item.composition_id, item.reference_base_date)
            for service in request.services
            for item in service.compositions
        }
    )

    def cache_key(key: tuple[str, str]) -> CompositionInputsKey:
        return CompositionInputsKey(
            source_file_uf=request.source_file_uf,
            methodology=request.methodology,
            type_system=request.type_system,
            monetary_base_date=request.monetary_base_date,
            composition_id=key[0],
            reference_base_date=key[1],
        )

    valued: dict[tuple[str, str], ValuedComposition] = {}
    issues: list[ValidationIssue] = []

    # Com valores de insumo ou estruturas do orçamento (13, passos 1 e 2) a
    # valorização é deste orçamento: não lê nem grava o cache, só do SICRO.
    if request.input_values or request.composition_structures:
        cache = None

    if cache is not None and not refresh and keys:
        cached = cache.get_many([cache_key(key) for key in keys])
        for key in keys:
            composition = cached.get(cache_key(key))
            if composition is not None:
                valued[key] = composition

    hits = len(valued)
    missing = [key for key in keys if key not in valued]

    def value(key: tuple[str, str]):
        composition_id, reference_base_date = key
        try:
            return key, port.value_inputs(
                source_file_uf=request.source_file_uf,
                methodology=request.methodology,
                type_system=request.type_system,
                monetary_base_date=request.monetary_base_date,
                composition_id=composition_id,
                reference_base_date=reference_base_date,
                **({"input_values": request.input_values} if request.input_values else {}),
                **(
                    {"compositions": structures}
                    if (structures := request.structures_for(reference_base_date))
                    else {}
                ),
            ), None
        except NotImplementedError:
            raise
        except Exception as exc:  # noqa: BLE001 - vira issue, como no cálculo
            return key, None, exc

    calculated: dict[tuple[str, str], ValuedComposition] = {}

    # Calculador em lote: uma chamada por data-base de referência; o que o
    # lote não trouxer (lote fora do ar) segue pelo caminho de antes.
    remaining = _value_in_batch(port, request, missing, calculated, issues)

    if remaining:
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(remaining))) as pool:
            for key, result, error in pool.map(value, remaining):
                if error is not None:
                    issues.append(
                        ValidationIssue(
                            code="COMPOSITION_CALCULATION_ERROR",
                            severity="CRITICAL",
                            entity="CompositionItem",
                            entity_id=key[0],
                            message=str(error),
                        )
                    )
                else:
                    calculated[key] = result

    if cache is not None and calculated:
        cache.save_many({cache_key(key): result for key, result in calculated.items()})

    valued.update(calculated)

    return valued, issues, CacheStats(hits=hits, misses=len(missing), refreshed=refresh)


def _value_in_batch(port, request, missing, calculated, issues) -> list[tuple[str, str]]:
    """Valoriza em lote (value_inputs_many) o que falta, quando o porto
    valoriza em lote. Preenche calculated e issues como o caminho de
    antes e devolve o que ainda falta."""
    if getattr(port, "supports_batch", False) is not True or not missing:
        return missing

    by_reference: dict[str, list[str]] = {}
    for composition_id, reference_base_date in missing:
        by_reference.setdefault(reference_base_date, []).append(composition_id)

    remaining: list[tuple[str, str]] = []
    for reference_base_date, codes in by_reference.items():
        try:
            valued = port.value_inputs_many(
                source_file_uf=request.source_file_uf,
                methodology=request.methodology,
                type_system=request.type_system,
                monetary_base_date=request.monetary_base_date,
                reference_base_date=reference_base_date,
                codes=codes,
                input_values=request.input_values or (),
                compositions=request.structures_for(reference_base_date),
            )
        except Exception as exc:  # noqa: BLE001 - volta ao caminho de antes
            logger.warning("Valorização em lote indisponível (%s); uma composição por vez.", exc)
            remaining.extend((code, reference_base_date) for code in codes)
            continue

        for code in codes:
            result = valued.get(code)
            key = (code, reference_base_date)
            if result is None:
                remaining.append(key)
            elif isinstance(result, Exception):
                issues.append(
                    ValidationIssue(
                        code="COMPOSITION_CALCULATION_ERROR",
                        severity="CRITICAL",
                        entity="CompositionItem",
                        entity_id=code,
                        message=str(result),
                    )
                )
            else:
                calculated[key] = result
    return remaining


def _empty_entry(item) -> dict:
    return {
        "group": item.group,
        "code": item.code,
        "description": item.description,
        "unit": item.unit,
        "quantity": Decimal("0"),
        "productive_quantity": Decimal("0") if item.group == "EQ" else None,
        "unproductive_quantity": Decimal("0") if item.group == "EQ" else None,
        "unit_price": item.unit_price,
        "productive_price": item.productive_price,
        "unproductive_price": item.unproductive_price,
        "total_cost": Decimal("0"),
        "composition_codes": [],
    }


def build_input_curves(
    request: BudgetCalculationRequest,
    valued: dict[tuple[str, str], ValuedComposition],
    *,
    a_limit: Decimal = DEFAULT_A_LIMIT,
    b_limit: Decimal = DEFAULT_B_LIMIT,
) -> AbcInputsResult:
    if not (Decimal("0") < a_limit < b_limit <= HUNDRED):
        raise ValueError("Os limites precisam respeitar 0 < A < B ≤ 100.")

    entries: dict[tuple[str, str], dict] = {}
    compositions_cost = Decimal("0")
    fic_cost = Decimal("0")
    residuals: dict[str, Decimal] = {}

    for service in request.services:
        for item in service.compositions:
            composition = valued[(item.composition_id, item.reference_base_date)]
            # Quantidade da composição no orçamento, na unidade dela.
            amount = service.quantity * item.factor

            compositions_cost += (composition.unit_cost * amount).quantize(CENTS)
            fic_cost += composition.fic_cost * amount
            # Parte da composição que não vai para insumo nem FIC.
            residual = (
                composition.unit_cost
                - sum((valued_input.total_cost for valued_input in composition.inputs), Decimal("0"))
                - composition.fic_cost
            ) * amount
            residuals[item.composition_id] = residuals.get(item.composition_id, Decimal("0")) + residual

            for valued_input in composition.inputs:
                entry = entries.setdefault(
                    (valued_input.group, valued_input.code),
                    _empty_entry(valued_input),
                )
                entry["quantity"] += valued_input.quantity * amount
                entry["total_cost"] += valued_input.total_cost * amount
                if valued_input.group == "EQ":
                    entry["productive_quantity"] += (valued_input.productive_quantity or 0) * amount
                    entry["unproductive_quantity"] += (valued_input.unproductive_quantity or 0) * amount
                if item.composition_id not in entry["composition_codes"]:
                    entry["composition_codes"].append(item.composition_id)

    groups = tuple(
        _group_curve(
            group,
            [entry for (entry_group, _), entry in entries.items() if entry_group == group],
            a_limit,
            b_limit,
        )
        for group in GROUPS
    )

    inputs_cost = sum((curve.total_cost for curve in groups), Decimal("0.00"))
    fic_cost = fic_cost.quantize(CENTS)

    return AbcInputsResult(
        a_limit=a_limit,
        b_limit=b_limit,
        compositions_cost=compositions_cost,
        inputs_cost=inputs_cost,
        fic_cost=fic_cost,
        rounding=compositions_cost - inputs_cost - fic_cost,
        groups=groups,
        rounding_by_composition=tuple(
            (code, value.quantize(CENTS))
            for code, value in sorted(residuals.items(), key=lambda pair: -abs(pair[1]))[:10]
            if abs(value) >= Decimal("0.01")
        ),
    )


def _optional(value: Decimal | None, step: Decimal) -> Decimal | None:
    return value.quantize(step) if value is not None else None


def _group_curve(
    group: str,
    entries: list[dict],
    a_limit: Decimal,
    b_limit: Decimal,
) -> AbcInputGroupCurve:
    for entry in entries:
        entry["total_cost"] = entry["total_cost"].quantize(CENTS)

    ordered = sorted(entries, key=lambda entry: (-entry["total_cost"], entry["code"]))
    total = sum((entry["total_cost"] for entry in ordered), Decimal("0.00"))

    items: list[AbcInputItem] = []
    accumulated = Decimal("0.00")

    for order, entry in enumerate(ordered, start=1):
        before = accumulated / total * HUNDRED if total > 0 else Decimal("0")
        accumulated += entry["total_cost"]

        items.append(
            AbcInputItem(
                order=order,
                group=group,
                code=entry["code"],
                description=entry["description"],
                unit=entry["unit"],
                quantity=entry["quantity"].quantize(QUANTITY),
                unit_price=entry["unit_price"],
                productive_quantity=_optional(entry["productive_quantity"], QUANTITY),
                unproductive_quantity=_optional(entry["unproductive_quantity"], QUANTITY),
                productive_price=entry["productive_price"],
                unproductive_price=entry["unproductive_price"],
                total_cost=entry["total_cost"],
                participation=(
                    (entry["total_cost"] / total * HUNDRED).quantize(PERCENT)
                    if total > 0
                    else Decimal("0.0000")
                ),
                accumulated_participation=(
                    (accumulated / total * HUNDRED).quantize(PERCENT)
                    if total > 0
                    else Decimal("0.0000")
                ),
                # A classe usa o acumulado sem arredondar (mesma regra da
                # curva das composições).
                classification=classify(before, a_limit, b_limit),
                composition_codes=tuple(entry["composition_codes"]),
            )
        )

    classes = []
    for classification in ("A", "B", "C"):
        members = [item for item in items if item.classification == classification]
        class_cost = sum((item.total_cost for item in members), Decimal("0.00"))
        classes.append(
            AbcInputClass(
                classification=classification,
                count=len(members),
                total_cost=class_cost,
                participation=(
                    (class_cost / total * HUNDRED).quantize(PERCENT)
                    if total > 0
                    else Decimal("0.0000")
                ),
            )
        )

    return AbcInputGroupCurve(
        group=group,
        total_cost=total,
        items=tuple(items),
        classes=tuple(classes),
    )
