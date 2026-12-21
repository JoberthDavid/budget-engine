from decimal import Decimal
from unittest.mock import Mock

from app.application.calculate_budget import CalculateBudget
from app.domain.models import (
    BudgetCalculationRequest,
    CompositionItemInput,
    ServiceItemInput,
)
from app.ports.bdi_provider import BDINotFoundError, BudgetBDIFactor
from app.ports.composition_calculator import CalculatedComposition


def _critical(issues):
    return [issue for issue in issues if issue.severity == "CRITICAL"]


def _service(service_id, *compositions, bdi=None, factor="1"):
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
                factor=Decimal(factor),
                budget_bdi_id=bdi,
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


def _calculator(unit_cost="100.00"):
    calculator = Mock()
    calculator.calculate.side_effect = lambda **kwargs: CalculatedComposition(
        composition_id=kwargs["composition_id"],
        reference_base_date=kwargs["reference_base_date"],
        unit_cost=Decimal(unit_cost),
    )
    return calculator


def test_mesma_composicao_com_mesma_data_base_em_servicos_diferentes():
    _, budget, issues = CalculateBudget(_calculator()).execute(
        _request(
            _service("1", ("4915757", "2023-07-01")),
            _service("2", ("4915757", "2023-07-01")),
        )
    )

    assert _critical(issues) == []
    assert budget.total_cost == Decimal("2000.00")


def test_fator_com_dez_casas_preserva_precisao_no_custo_calculado():
    _, budget, issues = CalculateBudget(_calculator("1000000")).execute(
        _request(
            _service(
                "1",
                ("4915757", "2023-07-01"),
                factor="1.1234567891",
            )
        )
    )

    assert _critical(issues) == []
    composition = budget.services[0].compositions[0]
    assert composition.factor == Decimal("1.1234567891")
    # 1.000.000 × 1,1234567891 × 10, arredondado apenas ao centavo.
    assert composition.total_cost == Decimal("11234567.89")


def test_mesma_composicao_com_datas_base_diferentes_e_rejeitada():
    _, budget, issues = CalculateBudget(_calculator()).execute(
        _request(
            _service("1", ("4915757", "2023-07-01")),
            _service("2", ("4915757", "2017-01-01"), ("1416201", "2017-01-01")),
        )
    )

    assert budget is None
    critical = _critical(issues)
    assert [(issue.code, issue.entity_id) for issue in critical] == [
        ("COMPOSITION_REFERENCE_DATE_CONFLICT", "4915757")
    ]
    assert "2023-07-01 e 2017-01-01" in critical[0].message


def _bdi_provider(factor="1.224524"):
    provider = Mock()
    provider.factor.side_effect = lambda **kwargs: BudgetBDIFactor(
        budget_bdi_id=kwargs["budget_bdi_id"],
        name="BDI padrão",
        pv_over_cd=Decimal(factor),
        bdi_over_cd=(Decimal(factor) - 1) * 100,
    )
    return provider


def test_aplica_o_bdi_do_vinculo_no_preco():
    provider = _bdi_provider()

    _, budget, issues = CalculateBudget(_calculator(), provider).execute(
        _request(
            _service("1", ("4915757", "2023-07-01"), bdi="5"),
            _service("2", ("1416201", "2023-07-01"), bdi="5"),
        )
    )

    assert issues == []
    composition = budget.services[0].compositions[0]
    assert composition.total_cost == Decimal("1000.00")
    assert composition.unit_price == Decimal("122.45")
    assert composition.total_price == Decimal("1224.52")
    assert composition.bdi_percent == Decimal("22.452400")
    assert budget.services[0].total_price == Decimal("1224.52")
    assert budget.services[0].unit_price == Decimal("122.45")
    assert budget.total_cost == Decimal("2000.00")
    assert budget.total_price == Decimal("2449.04")
    assert budget.total_bdi == Decimal("449.04")
    # Cada BDI é calculado uma vez, com o orçamento do pedido.
    provider.factor.assert_called_once_with(budget_id="1", budget_bdi_id="5")


def test_composicao_sem_bdi_gera_aviso_e_preco_igual_ao_custo():
    _, budget, issues = CalculateBudget(_calculator(), _bdi_provider()).execute(
        _request(_service("1", ("4915757", "2023-07-01")))
    )

    assert budget is not None
    assert [(issue.code, issue.severity) for issue in issues] == [
        ("COMPOSITION_WITHOUT_BDI", "WARNING")
    ]
    assert budget.total_price == budget.total_cost == Decimal("1000.00")
    assert budget.services[0].compositions[0].bdi_percent is None


def test_bdi_invalido_impede_o_calculo():
    provider = Mock()
    provider.factor.side_effect = BDINotFoundError("BDI do orçamento não encontrado: 9.")

    _, budget, issues = CalculateBudget(_calculator(), provider).execute(
        _request(_service("1", ("4915757", "2023-07-01"), bdi="9"))
    )

    assert budget is None
    assert [(issue.code, issue.entity_id) for issue in issues] == [("BDI_CALCULATION_ERROR", "9")]


def test_fit_vai_so_para_as_composicoes_marcadas():
    """UC-9: o provedor dá o FIT por (serviço, composição); o cálculo o
    repassa só àquela composição e devolve o FIT no resultado."""
    calculator = _calculator()

    def fit(request):
        return {("1", "4915757"): Decimal("0.0193")}, []

    _, budget, issues = CalculateBudget(calculator, fit_percentages=fit).execute(
        _request(
            _service("1", ("4915757", "2023-07-01")),
            _service("2", ("4915757", "2023-07-01")),
        )
    )

    assert _critical(issues) == []
    calls = calculator.calculate.call_args_list
    assert calls[0].kwargs["fit_percentage"] == Decimal("0.0193")
    # Sem FIT, o pedido é o mesmo de antes do UC-9 (sem o parâmetro).
    assert "fit_percentage" not in calls[1].kwargs
    assert [
        composition.fit_percentage
        for service in budget.services
        for composition in service.compositions
    ] == [Decimal("0.0193"), Decimal("0")]
