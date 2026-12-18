from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class CalculatedComposition:
    composition_id: str
    reference_base_date: str
    unit_cost: Decimal


class CompositionCalculatorPort:
    """Porta para o composition-engine. O domínio não conhece o framework nem HTTP."""

    def calculate(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        composition_id: str,
        reference_base_date: str,
        overrides: dict,
        fit_percentage: Decimal = Decimal("0"),
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> CalculatedComposition:
        """fit_percentage: FIT do orçamento em fração (UC-9); 0 = sem FIT.
        input_values: InputValueInput do orçamento (13, passo 1)."""
        raise NotImplementedError
    

class CompositionProviderError(RuntimeError):
    """Erro abstrato de um fornecedor de cálculo de composição."""


class CompositionNotFoundError(CompositionProviderError):
    pass


class CompositionEngineAuthenticationError(
    CompositionProviderError
):
    pass


class CompositionProviderUnavailableError(
    CompositionProviderError
):
    pass


class CompositionProviderRequestError(
    CompositionProviderError
):
    pass


class CompositionEngineContractError(
    CompositionProviderError
):
    pass


class CompositionEngineConfigurationError(
    CompositionProviderError
):
    pass


class CompositionOverridesUnsupportedError(
    CompositionProviderError
):
    pass

@dataclass(frozen=True)
class ValuedInput:
    """Insumo valorizado, por unidade da composição (composition-engine)."""

    group: str
    code: str
    description: str
    unit: str
    quantity: Decimal
    unit_price: Decimal | None
    productive_quantity: Decimal | None
    unproductive_quantity: Decimal | None
    productive_price: Decimal | None
    unproductive_price: Decimal | None
    total_cost: Decimal


@dataclass(frozen=True)
class ValuedComposition:
    """Insumos valorizados de uma composição, por unidade dela.

    unit_cost = inputs_cost + unallocated_cost; o não alocado é o FIC das
    composições da árvore (fic_cost) mais os arredondamentos do cálculo.
    """

    composition_id: str
    reference_base_date: str
    unit_cost: Decimal
    inputs_cost: Decimal
    fic_cost: Decimal
    unallocated_cost: Decimal
    inputs: tuple[ValuedInput, ...]


class CompositionInputsPort:
    """Porta para os insumos valorizados de uma composição."""

    def value_inputs(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        composition_id: str,
        reference_base_date: str,
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> ValuedComposition:
        raise NotImplementedError


@dataclass(frozen=True)
class CompositionInputsKey:
    """O que determina os insumos valorizados de uma composição.

    A valorização é por unidade da composição: não depende da quantidade
    no orçamento. A mesma chave serve a qualquer orçamento.
    """

    source_file_uf: str
    methodology: str
    type_system: str
    monetary_base_date: str
    composition_id: str
    reference_base_date: str


class CompositionInputsCachePort:
    """Guarda os insumos valorizados de cada composição no seu contexto."""

    def get_many(
        self,
        keys: list[CompositionInputsKey],
    ) -> dict[CompositionInputsKey, ValuedComposition]:
        raise NotImplementedError

    def save_many(
        self,
        valued: dict[CompositionInputsKey, ValuedComposition],
    ) -> None:
        raise NotImplementedError
