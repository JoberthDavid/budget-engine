from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class CompositionItemInput:
    composition_id: str
    reference_base_date: str
    factor: Decimal
    # Vínculo de BDI do orçamento (BudgetBDI); None = sem BDI.
    budget_bdi_id: str | None = None
    # Transporte por unidade da composição (UC-10, transporte nas
    # composições): soma-se ao custo unitário do composition-engine.
    transport_unit_cost: Decimal = Decimal("0")
    # UC-9: FIT do orçamento (fração) quando a composição está marcada
    # como sujeita à interferência do tráfego; 0 = cálculo de referência.
    fit_percentage: Decimal = Decimal("0")


@dataclass(frozen=True)
class ServiceItemInput:
    id: str
    code: str
    description: str
    unit: str
    quantity: Decimal
    compositions: tuple[CompositionItemInput, ...]


@dataclass(frozen=True)
class InputValueInput:
    """Valor de insumo do orçamento (13, passo 1): substitui o do SICRO em
    todas as composições do orçamento. classification só para equipamento
    (PR ou IM); None vale para qualquer classificação do insumo."""

    code: str
    value: Decimal
    classification: str | None = None
    # UC-19: insumo próprio (fora do SICRO), com grupo e unidade.
    own: bool = False
    group: str | None = None
    unit: str | None = None
    # Cotações: insumo novo que substitui este item do SICRO; a linha do
    # cálculo mostra o código e a descrição dele.
    substitute_code: str | None = None
    substitute_description: str | None = None

    def engine_data(self) -> dict:
        """Formato do composition-engine (input_values)."""
        data = {"code": self.code, "value": str(self.value), "classification": self.classification or None}
        if self.own:
            data.update(own=True, group=self.group, unit=self.unit)
        elif self.group and self.unit:
            # Cotações: sem preço no SICRO da UF/data-base, o composition-engine
            # usa o valor com este grupo e esta unidade.
            data.update(group=self.group, unit=self.unit)
        if self.substitute_code:
            data.update(substitute_code=self.substitute_code, substitute_description=self.substitute_description)
        return data


@dataclass(frozen=True)
class CompositionStructureInput:
    """Estrutura de composição do orçamento (13, passo 2): substitui a do
    SICRO nas composições do orçamento com a mesma data-base de
    referência. payload está no formato do composition-engine."""

    code: str
    reference_base_date: str
    payload: dict = field(hash=False, compare=False)


@dataclass(frozen=True)
class BudgetCalculationRequest:
    project_id: str
    source_file_uf: str
    methodology: str
    type_system: str
    monetary_base_date: str
    services: tuple[ServiceItemInput, ...]
    budget_id: str | None = None
    overrides: dict[str, Any] = field(default_factory=dict)
    # UC-12: serviço com quantidade zero fica fora do cálculo (aviso) em vez
    # de impedi-lo. Vale para o orçamento com quantidades dos planos e para o
    # cálculo de um plano (serviço que o plano não mede).
    skip_zero_quantity: bool = False
    # 13, passo 1: valores de insumo gravados no orçamento.
    input_values: tuple[InputValueInput, ...] = ()
    # 13, passo 2: estruturas de composição gravadas no orçamento.
    composition_structures: tuple[CompositionStructureInput, ...] = ()

    def structures_for(self, reference_base_date: str) -> tuple[dict, ...]:
        """Estruturas do orçamento que valem numa data-base de referência
        (as composições próprias, UC-19, valem em todas: data-base "*").
        A estrutura da data-base vence a "*" do mesmo código: a cópia da
        composição própria feita na finalização congela a estrutura dela."""
        dated = [item for item in self.composition_structures if item.reference_base_date == reference_base_date]
        codes = {item.code for item in dated}
        return tuple(item.payload for item in dated) + tuple(
            item.payload
            for item in self.composition_structures
            if item.reference_base_date == "*" and item.code not in codes
        )

@dataclass(frozen=True)
class ValidationIssue:
    code: str
    severity: str
    entity: str
    entity_id: str
    message: str


@dataclass(frozen=True)
class CompositionResult:
    composition_id: str
    reference_base_date: str
    factor: Decimal
    unit_cost: Decimal
    total_cost: Decimal
    # Preço com BDI. Sem BDI, o preço é o próprio custo (BDI 0 %).
    budget_bdi_id: str | None = None
    bdi_percent: Decimal | None = None
    unit_price: Decimal | None = None
    total_price: Decimal | None = None
    # Parcela de transporte já incluída em unit_cost.
    transport_unit_cost: Decimal = Decimal("0")
    # UC-9: FIT aplicado à composição (fração; 0 sem FIT).
    fit_percentage: Decimal = Decimal("0")


@dataclass(frozen=True)
class ServiceItemResult:
    id: str
    code: str
    description: str
    unit: str
    quantity: Decimal
    unit_cost: Decimal
    total_cost: Decimal
    compositions: tuple[CompositionResult, ...]
    unit_price: Decimal | None = None
    total_price: Decimal | None = None


@dataclass(frozen=True)
class CalculatedBudget:
    id: str
    project_id: str
    source_file_uf: str
    methodology: str
    type_system: str
    monetary_base_date: str
    total_cost: Decimal
    services: tuple[ServiceItemResult, ...]
    total_price: Decimal | None = None
    # total_price - total_cost
    total_bdi: Decimal | None = None
