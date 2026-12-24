"""Valorização dos insumos com o porto em lote (valorizar-insumos-composicoes-lote)."""

from decimal import Decimal
from unittest.mock import Mock

from app.application.abc_inputs import value_compositions
from app.ports.composition_calculator import CompositionNotFoundError, ValuedComposition
from tests.application.test_calculate_budget import _request, _service


def _valued(code, reference):
    return ValuedComposition(
        composition_id=code, reference_base_date=reference, unit_cost=Decimal("10"),
        inputs_cost=Decimal("10"), fic_cost=Decimal("0"), unallocated_cost=Decimal("0"), inputs=(),
    )


class BatchPort:
    supports_batch = True

    def __init__(self, fail=False):
        self.batches = []
        self.fail = fail
        self.single = Mock(side_effect=lambda **kwargs: _valued(kwargs["composition_id"], kwargs["reference_base_date"]))

    def value_inputs(self, **kwargs):
        return self.single(**kwargs)

    def value_inputs_many(self, *, reference_base_date, codes, **kwargs):
        self.batches.append((reference_base_date, list(codes)))
        if self.fail:
            raise RuntimeError("sem a operação")
        return {
            code: CompositionNotFoundError(f"Composição {code} sem dados para o cálculo: x")
            if code == "0000000" else _valued(code, reference_base_date)
            for code in codes
        }


def test_uma_chamada_por_data_base_e_erro_como_pendencia():
    port = BatchPort()
    request = _request(
        _service("1", ("4915757", "2023-07-01"), ("0000000", "2023-07-01")),
        _service("2", ("4915757", "2023-07-01"), ("4011459", "2024-01-01")),
    )

    valued, issues, stats = value_compositions(request, port)

    assert sorted(port.batches) == [("2023-07-01", ["0000000", "4915757"]), ("2024-01-01", ["4011459"])]
    assert set(valued) == {("4915757", "2023-07-01"), ("4011459", "2024-01-01")}
    assert [(issue.code, issue.entity_id) for issue in issues] == [("COMPOSITION_CALCULATION_ERROR", "0000000")]
    port.single.assert_not_called()
    assert stats.misses == 3


def test_lote_fora_do_ar_volta_a_uma_por_vez():
    port = BatchPort(fail=True)
    request = _request(_service("1", ("4915757", "2023-07-01"), ("5914314", "2023-07-01")))

    valued, issues, _ = value_compositions(request, port)

    assert issues == []
    assert len(valued) == 2
    assert port.single.call_count == 2
