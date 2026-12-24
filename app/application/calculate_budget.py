from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import Callable
from uuid import uuid4

from app.domain.models import (
    BudgetCalculationRequest,
    CalculatedBudget,
    CompositionResult,
    ServiceItemResult,
    ValidationIssue,
)
from app.ports.bdi_provider import BDIProviderPort, BudgetBDIFactor
from app.ports.composition_calculator import CompositionCalculatorPort

CENTS = Decimal("0.01")

logger = logging.getLogger(__name__)


class CalculateBudget:
    """Caso de uso do cálculo oficial do Budget."""

    def __init__(
        self,
        composition_calculator: CompositionCalculatorPort,
        bdi_provider: BDIProviderPort | None = None,
        transport_costs: Callable[
            [BudgetCalculationRequest],
            tuple[dict[tuple[str, str, str], Decimal], list[ValidationIssue]],
        ] | None = None,
        fit_percentages: Callable[
            [BudgetCalculationRequest],
            tuple[dict[tuple[str, str], Decimal], list[ValidationIssue]],
        ] | None = None,
    ) -> None:
        self._composition_calculator = composition_calculator
        # Sem provedor (testes antigos, chamadas sem orçamento gravado),
        # nenhuma composição recebe BDI.
        self._bdi_provider = bdi_provider
        # UC-10: custo do transporte por unidade de cada composição
        # (serviço, composição, data-base); sem ele, nada de transporte.
        self._transport_costs = transport_costs
        # UC-9: FIT de cada composição marcada ((id do serviço, código da
        # composição) -> fração); sem ele, nenhuma composição tem FIT.
        self._fit_percentages = fit_percentages

    def execute(
        self, request: BudgetCalculationRequest
    ) -> tuple[str, CalculatedBudget | None, list[ValidationIssue]]:
        calculation_id = str(uuid4())
        issues: list[ValidationIssue] = []
        service_results: list[ServiceItemResult] = []

        request = _without_zero_quantities(request, issues)
        issues.extend(_reference_date_conflicts(request))
        request = self._with_transports(request, issues)
        request = self._with_fit(request, issues)
        bdis = self._load_bdis(request, issues)
        precalculated = self._calculate_in_batch(request)

        for service in request.services:
            composition_results: list[CompositionResult] = []

            for item in service.compositions:
                try:
                    calculated = _precalculated(precalculated, item) or self._composition_calculator.calculate(
                        source_file_uf=request.source_file_uf,
                        methodology=request.methodology,
                        type_system=request.type_system,
                        monetary_base_date=request.monetary_base_date,
                        composition_id=item.composition_id,
                        reference_base_date=item.reference_base_date,
                        overrides=request.overrides,
                        **(
                            {"fit_percentage": item.fit_percentage}
                            if item.fit_percentage
                            else {}
                        ),
                        **(
                            {"input_values": request.input_values}
                            if request.input_values
                            else {}
                        ),
                        **(
                            {"compositions": structures}
                            if (structures := request.structures_for(item.reference_base_date))
                            else {}
                        ),
                    )
                except NotImplementedError:
                    raise
                except Exception as exc:
                    issues.append(
                        ValidationIssue(
                            code="COMPOSITION_CALCULATION_ERROR",
                            severity="CRITICAL",
                            entity="CompositionItem",
                            entity_id=item.composition_id,
                            message=str(exc),
                        )
                    )
                    continue

                unit_cost = calculated.unit_cost + item.transport_unit_cost
                total_cost = (unit_cost * item.factor * service.quantity).quantize(CENTS)
                bdi = bdis.get(item.budget_bdi_id) if item.budget_bdi_id else None
                multiplier = bdi.pv_over_cd if bdi else Decimal("1")

                if not item.budget_bdi_id:
                    issues.append(
                        ValidationIssue(
                            code="COMPOSITION_WITHOUT_BDI",
                            severity="WARNING",
                            entity="CompositionItem",
                            entity_id=item.composition_id,
                            message=(
                                f"A composição {item.composition_id} do serviço "
                                f"{service.code} está sem BDI: o preço é o custo direto."
                            ),
                        )
                    )

                composition_results.append(
                    CompositionResult(
                        composition_id=item.composition_id,
                        reference_base_date=item.reference_base_date,
                        factor=item.factor,
                        unit_cost=unit_cost,
                        total_cost=total_cost,
                        budget_bdi_id=item.budget_bdi_id,
                        bdi_percent=bdi.bdi_over_cd if bdi else None,
                        unit_price=(unit_cost * multiplier).quantize(CENTS),
                        total_price=(total_cost * multiplier).quantize(CENTS),
                        transport_unit_cost=item.transport_unit_cost,
                        fit_percentage=item.fit_percentage,
                    )
                )

            service_total = sum((x.total_cost for x in composition_results), Decimal("0.00"))
            service_price = sum((x.total_price or x.total_cost for x in composition_results), Decimal("0.00"))
            unit_cost = (
                (service_total / service.quantity).quantize(CENTS)
                if service.quantity > 0
                else Decimal("0.00")
            )
            unit_price = (
                (service_price / service.quantity).quantize(CENTS)
                if service.quantity > 0
                else Decimal("0.00")
            )

            if service.quantity == 0:
                issues.append(
                    ValidationIssue(
                        code="SERVICE_ITEM_ZERO_QUANTITY",
                        severity="CRITICAL",
                        entity="ServiceItem",
                        entity_id=service.id,
                        message="Informe uma quantidade maior que zero ou remova o ServiceItem.",
                    )
                )

            service_results.append(
                ServiceItemResult(
                    id=service.id,
                    code=service.code,
                    description=service.description,
                    unit=service.unit,
                    quantity=service.quantity,
                    unit_cost=unit_cost,
                    total_cost=service_total,
                    compositions=tuple(composition_results),
                    unit_price=unit_price,
                    total_price=service_price,
                )
            )

        if any(issue.severity == "CRITICAL" for issue in issues):
            return calculation_id, None, issues

        total = sum((s.total_cost for s in service_results), Decimal("0.00"))
        total_price = sum((s.total_price or s.total_cost for s in service_results), Decimal("0.00"))
        budget = CalculatedBudget(
            id=request.budget_id or str(uuid4()),
            project_id=request.project_id,
            source_file_uf=request.source_file_uf,
            methodology=request.methodology,
            type_system=request.type_system,
            monetary_base_date=request.monetary_base_date,
            total_cost=total,
            services=tuple(service_results),
            total_price=total_price,
            total_bdi=total_price - total,
        )
        return calculation_id, budget, issues

    def _with_transports(
        self,
        request: BudgetCalculationRequest,
        issues: list[ValidationIssue],
    ) -> BudgetCalculationRequest:
        if self._transport_costs is None:
            return request

        costs, transport_issues = self._transport_costs(request)
        issues.extend(transport_issues)
        if not costs:
            return request

        return replace(
            request,
            services=tuple(
                replace(
                    service,
                    compositions=tuple(
                        replace(
                            item,
                            transport_unit_cost=costs.get(
                                (str(service.id), item.composition_id, item.reference_base_date),
                                item.transport_unit_cost,
                            ),
                        )
                        for item in service.compositions
                    ),
                )
                for service in request.services
            ),
        )

    def _with_fit(
        self,
        request: BudgetCalculationRequest,
        issues: list[ValidationIssue],
    ) -> BudgetCalculationRequest:
        if self._fit_percentages is None:
            return request

        percentages, fit_issues = self._fit_percentages(request)
        issues.extend(fit_issues)
        if not percentages:
            return request

        return replace(
            request,
            services=tuple(
                replace(
                    service,
                    compositions=tuple(
                        replace(
                            item,
                            fit_percentage=percentages.get(
                                (str(service.id), item.composition_id), item.fit_percentage
                            ),
                        )
                        for item in service.compositions
                    ),
                )
                for service in request.services
            ),
        )

    def _calculate_in_batch(self, request: BudgetCalculationRequest) -> dict:
        """Calcula de uma vez as composições distintas do orçamento, uma
        chamada por data-base de referência, quando o calculador calcula em
        lote. O laço do execute() usa o resultado e só chama calculate()
        para o que faltar: com o lote fora do ar, o cálculo é o de antes."""
        calculator = self._composition_calculator
        if getattr(calculator, "supports_batch", False) is not True or request.overrides:
            return {}

        items_by_reference: dict[str, dict[tuple[str, Decimal], None]] = {}
        for service in request.services:
            for item in service.compositions:
                items_by_reference.setdefault(item.reference_base_date, {})[
                    (item.composition_id, item.fit_percentage or Decimal("0"))
                ] = None

        precalculated: dict = {}
        for reference_base_date, items in items_by_reference.items():
            try:
                calculated = calculator.calculate_many(
                    source_file_uf=request.source_file_uf,
                    methodology=request.methodology,
                    type_system=request.type_system,
                    monetary_base_date=request.monetary_base_date,
                    reference_base_date=reference_base_date,
                    items=list(items),
                    input_values=request.input_values or (),
                    compositions=request.structures_for(reference_base_date),
                )
            except Exception as exc:  # noqa: BLE001 - volta ao cálculo de uma em uma
                logger.warning("Cálculo em lote indisponível (%s); calculando uma composição por vez.", exc)
                continue
            for (code, fit), result in calculated.items():
                precalculated[(code, reference_base_date, fit)] = result
        return precalculated

    def _load_bdis(
        self,
        request: BudgetCalculationRequest,
        issues: list[ValidationIssue],
    ) -> dict[str, BudgetBDIFactor]:
        """Calcula uma vez cada BDI usado; vínculo inválido é issue crítica."""
        ids = {
            item.budget_bdi_id
            for service in request.services
            for item in service.compositions
            if item.budget_bdi_id
        }
        bdis: dict[str, BudgetBDIFactor] = {}

        if not ids:
            return bdis

        if self._bdi_provider is None:
            issues.append(
                ValidationIssue(
                    code="BDI_UNAVAILABLE",
                    severity="CRITICAL",
                    entity="BudgetBDI",
                    entity_id=",".join(sorted(ids)),
                    message="Os BDIs do orçamento não puderam ser lidos.",
                )
            )
            return bdis

        for budget_bdi_id in sorted(ids):
            try:
                bdis[budget_bdi_id] = self._bdi_provider.factor(
                    budget_id=request.budget_id,
                    budget_bdi_id=budget_bdi_id,
                )
            except NotImplementedError:
                raise
            except Exception as exc:
                issues.append(
                    ValidationIssue(
                        code="BDI_CALCULATION_ERROR",
                        severity="CRITICAL",
                        entity="BudgetBDI",
                        entity_id=budget_bdi_id,
                        message=str(exc),
                    )
                )

        return bdis


def _reference_date_conflicts(
    request: BudgetCalculationRequest,
) -> list[ValidationIssue]:
    """Uma composição usa uma só data-base de referência no orçamento."""
    first_date: dict[str, str] = {}
    issues: list[ValidationIssue] = []

    for service in request.services:
        for item in service.compositions:
            known = first_date.setdefault(
                item.composition_id,
                item.reference_base_date,
            )
            if known != item.reference_base_date:
                issues.append(
                    ValidationIssue(
                        code="COMPOSITION_REFERENCE_DATE_CONFLICT",
                        severity="CRITICAL",
                        entity="CompositionItem",
                        entity_id=item.composition_id,
                        message=(
                            f"A composição {item.composition_id} aparece com "
                            f"datas-base de referência {known} e "
                            f"{item.reference_base_date}. Use a mesma em "
                            "todo o orçamento."
                        ),
                    )
                )

    return issues



def _without_zero_quantities(
    request: BudgetCalculationRequest, issues: list[ValidationIssue]
) -> BudgetCalculationRequest:
    """UC-12: tira do cálculo os serviços com quantidade zero, com aviso."""
    if not request.skip_zero_quantity:
        return request
    kept = []
    for service in request.services:
        if service.quantity > 0:
            kept.append(service)
            continue
        issues.append(
            ValidationIssue(
                code="SERVICE_ITEM_NOT_PLANNED",
                severity="WARNING",
                entity="ServiceItem",
                entity_id=service.id,
                message=(
                    f"O serviço {service.code} não tem quantidade nos planos de "
                    "trabalho e ficou fora do cálculo."
                ),
            )
        )
    return replace(request, services=tuple(kept))


def _precalculated(precalculated: dict, item):
    """Resultado do lote para a composição; o erro dela sobe como subiria
    do calculate(). None: não veio no lote, calcular avulso."""
    result = precalculated.get(
        (item.composition_id, item.reference_base_date, item.fit_percentage or Decimal("0"))
    )
    if isinstance(result, Exception):
        raise result
    return result
