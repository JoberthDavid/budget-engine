"""Cálculo do orçamento com o calculador em lote (calcular-composicoes-lote)."""

from decimal import Decimal
from unittest.mock import Mock

from app.application.calculate_budget import CalculateBudget
from app.ports.composition_calculator import CalculatedComposition, CompositionNotFoundError
from tests.application.test_calculate_budget import _critical, _request, _service


class BatchCalculator:
    supports_batch = True

    def __init__(self, fail_batch=False):
        self.batches = []
        self.single = Mock(side_effect=lambda **kwargs: CalculatedComposition(
            composition_id=kwargs["composition_id"], reference_base_date=kwargs["reference_base_date"],
            unit_cost=Decimal("100.00"),
        ))
        self.fail_batch = fail_batch

    def calculate(self, **kwargs):
        return self.single(**kwargs)

    def calculate_many(self, *, reference_base_date, items, **kwargs):
        self.batches.append((reference_base_date, list(items)))
        if self.fail_batch:
            raise RuntimeError("gateway sem a operação")
        result = {}
        for code, fit in items:
            result[(code, fit)] = (
                CompositionNotFoundError(f"Composição {code} sem dados para o cálculo: sem preço")
                if code == "0000000"
                else CalculatedComposition(composition_id=code, reference_base_date=reference_base_date,
                                           unit_cost=Decimal("100.00"))
            )
        return result


def test_composicoes_distintas_numa_chamada_por_data_base():
    calculator = BatchCalculator()
    _, budget, issues = CalculateBudget(calculator).execute(
        _request(
            _service("1", ("4915757", "2023-07-01"), ("5914314", "2023-07-01")),
            _service("2", ("4915757", "2023-07-01"), ("4011459", "2024-01-01")),
        )
    )

    assert _critical(issues) == []
    assert budget.total_cost == Decimal("4000.00")
    assert sorted(calculator.batches) == [
        ("2023-07-01", [("4915757", Decimal("0")), ("5914314", Decimal("0"))]),
        ("2024-01-01", [("4011459", Decimal("0"))]),
    ]
    calculator.single.assert_not_called()


def test_erro_de_uma_composicao_vira_a_mesma_pendencia():
    calculator = BatchCalculator()
    _, budget, issues = CalculateBudget(calculator).execute(
        _request(_service("1", ("4915757", "2023-07-01"), ("0000000", "2023-07-01")))
    )

    critical = _critical(issues)
    assert [issue.code for issue in critical] == ["COMPOSITION_CALCULATION_ERROR"]
    assert critical[0].entity_id == "0000000"
    assert "sem dados para o cálculo" in critical[0].message
    assert budget is None  # erro crítico: como no cálculo de uma em uma


def test_lote_fora_do_ar_volta_ao_calculo_de_uma_em_uma():
    calculator = BatchCalculator(fail_batch=True)
    _, budget, issues = CalculateBudget(calculator).execute(
        _request(_service("1", ("4915757", "2023-07-01"), ("5914314", "2023-07-01")))
    )

    assert _critical(issues) == []
    assert budget.total_cost == Decimal("2000.00")
    assert calculator.single.call_count == 2
