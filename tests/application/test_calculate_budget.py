from decimal import Decimal
from unittest.mock import Mock

from app.application.calculate_budget import CalculateBudget
from app.domain.models import (
    BudgetCalculationRequest,
    CompositionItemInput,
    ServiceItemInput,
)
from app.ports.composition_calculator import CalculatedComposition


def _service(service_id, *compositions):
    return ServiceItemInput(
        id=service_id,
        code=f"S{service_id}",
        description="Tapa buraco",
        unit="m3",
        quantity=Decimal("10"),
        compositions=tuple(
            CompositionItemInput(
                composition_id=code,
                reference_base_date=date,
                factor=Decimal("1"),
            )
            for code, date in compositions
        ),
    )


def _request(*services):
    return BudgetCalculationRequest(
        project_id="1",
        source_file_uf="DF",
        methodology="SC",
        type_system="ON",
        monetary_base_date="2017-01-01",
        services=tuple(services),
        budget_id="1",
    )


def _calculator():
    calculator = Mock()
    calculator.calculate.side_effect = lambda **kwargs: CalculatedComposition(
        composition_id=kwargs["composition_id"],
        reference_base_date=kwargs["reference_base_date"],
        unit_cost=Decimal("100.00"),
    )
    return calculator


def test_mesma_composicao_com_mesma_data_base_em_servicos_diferentes():
    _, budget, issues = CalculateBudget(_calculator()).execute(
        _request(
            _service("1", ("4915757", "2023-07-01")),
            _service("2", ("4915757", "2023-07-01")),
        )
    )

    assert issues == []
    assert budget.total_cost == Decimal("2000.00")


def test_mesma_composicao_com_datas_base_diferentes_e_rejeitada():
    _, budget, issues = CalculateBudget(_calculator()).execute(
        _request(
            _service("1", ("4915757", "2023-07-01")),
            _service("2", ("4915757", "2017-01-01"), ("1416201", "2017-01-01")),
        )
    )

    assert budget is None
    assert [(issue.code, issue.entity_id) for issue in issues] == [
        ("COMPOSITION_REFERENCE_DATE_CONFLICT", "4915757")
    ]
    assert "2023-07-01 e 2017-01-01" in issues[0].message
