from decimal import Decimal
from unittest.mock import Mock

import pytest
import requests

from app.adapters.composition_engine import (
    GATEWAY_PATH,
    CompositionEngineAdapter,
)
from app.ports.composition_calculator import (
    CompositionEngineAuthenticationError,
    CompositionEngineConfigurationError,
    CompositionNotFoundError,
    CompositionProviderRequestError,
    CompositionProviderUnavailableError,
)


CALCULATION = {
    "source_file_uf": "DF",
    "methodology": "SC",
    "type_system": "ON",
    "monetary_base_date": "2017-01-01",
    "composition_id": "1416201",
    "reference_base_date": "2023-07-01",
    "overrides": {},
}


def _response(status_code, payload):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


def _adapter(response=None, **kwargs):
    session = Mock()
    if response is not None:
        session.post.return_value = response
    options = {
        "base_url": "https://manifold.example/",
        "token": "service-token",
        "session": session,
    }
    options.update(kwargs)
    return CompositionEngineAdapter(**options), session


def test_adapter_calcula_composicao_pelo_gateway_do_manifold():
    adapter, session = _adapter(
        _response(
            200,
            {
                "composition_id": "1416201",
                "reference_base_date": "2023-07-01",
                "unit_cost": "0.17",
            },
        )
    )

    result = adapter.calculate(**CALCULATION)

    assert result.composition_id == "1416201"
    assert result.reference_base_date == "2023-07-01"
    assert result.unit_cost == Decimal("0.17")

    session.post.assert_called_once()
    args, kwargs = session.post.call_args
    assert args == (f"https://manifold.example{GATEWAY_PATH}",)
    assert kwargs["headers"]["Authorization"] == "Bearer service-token"
    assert "X-API-Key" not in kwargs["headers"]
    # Estrutura e preços com datas-base distintas seguem sem alteração.
    assert kwargs["json"] == {
        "composition_code": "1416201",
        "source_file_uf": "DF",
        "methodology": "SC",
        "type_system": "ON",
        "monetary_base_date": "2017-01-01",
        "reference_base_date": "2023-07-01",
    }


def test_adapter_le_url_e_token_do_ambiente(monkeypatch):
    monkeypatch.setenv("MANIFOLD_API_BASE_URL", "http://127.0.0.1:8000/")
    monkeypatch.setenv("MANIFOLD_API_TOKEN", "env-token")

    adapter = CompositionEngineAdapter()

    assert adapter.base_url == "http://127.0.0.1:8000"
    assert adapter.token == "env-token"


@pytest.mark.parametrize(
    ("kwargs", "missing"),
    [
        ({"base_url": ""}, "MANIFOLD_API_BASE_URL"),
        ({"token": ""}, "MANIFOLD_API_TOKEN"),
    ],
)
def test_adapter_exige_configuracao(kwargs, missing):
    adapter, session = _adapter(**kwargs)

    with pytest.raises(CompositionEngineConfigurationError, match=missing):
        adapter.calculate(**CALCULATION)

    session.post.assert_not_called()


@pytest.mark.parametrize("status_code", [401, 403])
def test_adapter_token_recusado(status_code):
    adapter, _ = _adapter(_response(status_code, {"detail": "x"}))

    with pytest.raises(CompositionEngineAuthenticationError):
        adapter.calculate(**CALCULATION)


def test_adapter_traduz_404_do_composition_engine_repassado_como_502():
    adapter, _ = _adapter(
        _response(
            502,
            {
                "detail": (
                    "A integração retornou HTTP 404: No monetary value "
                    "matches the calculation criteria. Input: E9662."
                )
            },
        )
    )

    with pytest.raises(CompositionNotFoundError) as exc:
        adapter.calculate(**CALCULATION)

    assert str(exc.value) == (
        "Composição 1416201 sem dados para o cálculo: No monetary value "
        "matches the calculation criteria. Input: E9662"
    )


def test_adapter_404_direto():
    adapter, _ = _adapter(_response(404, {}))

    with pytest.raises(CompositionNotFoundError, match="não encontrada: 1416201"):
        adapter.calculate(**CALCULATION)


def test_adapter_traduz_422_repassado_como_502():
    adapter, _ = _adapter(
        _response(502, {"detail": "A integração retornou HTTP 422: [...]"})
    )

    with pytest.raises(CompositionProviderRequestError):
        adapter.calculate(**CALCULATION)


def test_adapter_gateway_indisponivel():
    adapter, _ = _adapter(
        _response(502, {"detail": "Não foi possível comunicar com a integração."})
    )

    with pytest.raises(CompositionProviderUnavailableError, match="HTTP 502"):
        adapter.calculate(**CALCULATION)


def test_adapter_sem_conexao_com_manifold():
    adapter, session = _adapter()
    session.post.side_effect = requests.ConnectionError()

    with pytest.raises(CompositionProviderUnavailableError, match="manifold-api"):
        adapter.calculate(**CALCULATION)


INPUTS_CONTEXT = {key: value for key, value in CALCULATION.items() if key != "overrides"}


def test_adapter_valoriza_insumos_pelo_gateway_do_manifold():
    from app.adapters.composition_engine import INPUTS_GATEWAY_PATH

    adapter, session = _adapter(
        _response(
            200,
            {
                "composition_id": "1416201",
                "reference_base_date": "2023-07-01",
                "monetary_base_date": "2017-01-01",
                "unit_cost": "0.17",
                "inputs_cost": "0.161",
                "fic_cost": "0.008",
                "unallocated_cost": "0.009",
                "inputs": [
                    {
                        "group": "EQ", "code": "E9571", "description": "Máquina", "unit": "h",
                        "quantity": "0.002", "unit_price": None,
                        "productive_quantity": "0.0015", "unproductive_quantity": "0.0005",
                        "productive_price": "80", "unproductive_price": "40", "total_cost": "0.14",
                    },
                    {
                        "group": "MO", "code": "P9824", "description": "Servente", "unit": "h",
                        "quantity": "0.001", "unit_price": "21", "productive_quantity": None,
                        "unproductive_quantity": None, "productive_price": None,
                        "unproductive_price": None, "total_cost": "0.021",
                    },
                ],
            },
        )
    )

    result = adapter.value_inputs(**INPUTS_CONTEXT)

    assert result.unit_cost == Decimal("0.17")
    assert result.fic_cost == Decimal("0.008")
    assert [item.code for item in result.inputs] == ["E9571", "P9824"]
    assert result.inputs[0].productive_price == Decimal("80")
    assert result.inputs[1].unit_price == Decimal("21")

    args, kwargs = session.post.call_args
    assert args[0] == f"https://manifold.example{INPUTS_GATEWAY_PATH}"
    assert kwargs["json"]["composition_code"] == "1416201"
    assert kwargs["headers"]["Authorization"] == "Bearer service-token"


def test_valorizar_insumos_traduz_o_404_da_composicao():
    adapter, _ = _adapter(
        _response(502, {"detail": "A integração retornou HTTP 404: Composição 9999999 não encontrada."})
    )

    with pytest.raises(CompositionNotFoundError, match="9999999"):
        adapter.value_inputs(**{**INPUTS_CONTEXT, "composition_id": "9999999"})


def test_adapter_envia_o_fit_quando_ha():
    """UC-9: o FIT vai como fit_percentage (fração) para o gateway."""
    adapter, session = _adapter(
        _response(
            200,
            {"composition_id": "1416201", "reference_base_date": "2023-07-01", "unit_cost": "0.18"},
        )
    )

    adapter.calculate(**CALCULATION, fit_percentage=Decimal("0.0193"))

    assert session.post.call_args.kwargs["json"]["fit_percentage"] == "0.0193"


def test_fatores_de_transporte_com_estruturas_vao_por_post():
    """UC-19, passo 3: com estruturas do orçamento, POST com elas no corpo;
    sem elas, o GET de sempre."""
    from transports.adapters.composition_engine import (
        STRUCTURES_GATEWAY_PATH,
        TRANSPORTS_GATEWAY_PATH,
        TransportFactorsAdapter,
    )

    payload = {"transports": [{
        "item_code": "PM-0001", "item_description": "Brita", "item_unit": "m³", "item_group": "MA",
        "via": "LN", "transport_code": "5914359", "transport_description": "LN", "transport_unit": "tkm",
        "factor": "1.65",
    }]}
    session = Mock()
    session.post.return_value = _response(200, payload)
    session.get.return_value = _response(200, {"transports": []})
    adapter = TransportFactorsAdapter(base_url="https://manifold.example/", token="t", session=session)
    context = {key: CALCULATION[key] for key in (
        "source_file_uf", "methodology", "type_system", "monetary_base_date", "reference_base_date")}

    factors = adapter.transport_factors(composition_id="PC-0001", compositions=({"generic_item": "PC-0001"},), **context)

    assert factors[0].factor == Decimal("1.65")
    url = session.post.call_args.args[0]
    assert url.endswith(STRUCTURES_GATEWAY_PATH)
    assert session.post.call_args.kwargs["json"]["compositions"] == [{"generic_item": "PC-0001"}]
    assert session.post.call_args.kwargs["json"]["composition_code"] == "PC-0001"

    assert adapter.transport_factors(composition_id="0307731", **context) == []
    assert session.get.call_args.args[0].endswith(TRANSPORTS_GATEWAY_PATH)


def test_calculate_many_manda_os_itens_e_devolve_resultado_ou_erro_por_item():
    from app.adapters.composition_engine import BATCH_GATEWAY_PATH

    adapter, session = _adapter(
        _response(
            200,
            {
                "reference_base_date": "2023-07-01",
                "results": [
                    {"composition_id": "1416201", "fit_percentage": "0", "unit_cost": "0.17"},
                    {"composition_id": "1416201", "fit_percentage": "0.05", "unit_cost": "0.18"},
                    {"composition_id": "9999999", "fit_percentage": "0", "error": "Composition not found: 9999999"},
                ],
            },
        )
    )

    result = adapter.calculate_many(
        source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        reference_base_date="2023-07-01",
        items=[("1416201", Decimal("0")), ("1416201", Decimal("0.05")), ("9999999", Decimal("0"))],
    )

    args, kwargs = session.post.call_args
    assert args == (f"https://manifold.example{BATCH_GATEWAY_PATH}",)
    assert kwargs["json"]["items"] == [
        {"composition_code": "1416201", "fit_percentage": "0"},
        {"composition_code": "1416201", "fit_percentage": "0.05"},
        {"composition_code": "9999999", "fit_percentage": "0"},
    ]
    assert kwargs["json"]["reference_base_date"] == "2023-07-01"
    assert result[("1416201", Decimal("0"))].unit_cost == Decimal("0.17")
    assert result[("1416201", Decimal("0.05"))].unit_cost == Decimal("0.18")
    error = result[("9999999", Decimal("0"))]
    assert isinstance(error, CompositionNotFoundError)
    assert "9999999 sem dados para o cálculo" in str(error)
    assert CompositionEngineAdapter.supports_batch is True


def test_value_inputs_many_devolve_a_valorizacao_ou_o_erro_por_codigo():
    from app.adapters.composition_engine import INPUTS_BATCH_GATEWAY_PATH

    valuation = {
        "composition_id": "1416201", "reference_base_date": "2023-07-01", "unit_cost": "10",
        "inputs_cost": "9", "fic_cost": "0.5", "unallocated_cost": "1",
        "inputs": [{"group": "MA", "code": "M001", "description": "Areia", "unit": "m3",
                    "quantity": "1", "unit_price": "9", "total_cost": "9"}],
    }
    adapter, session = _adapter(
        _response(200, {"reference_base_date": "2023-07-01", "monetary_base_date": "2017-01-01", "results": [
            {"composition_id": "1416201", "error": None, "valuation": valuation},
            {"composition_id": "9999999", "error": "Composition not found: 9999999", "valuation": None},
        ]})
    )

    result = adapter.value_inputs_many(
        source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        reference_base_date="2023-07-01", codes=["1416201", "9999999"],
    )

    args, kwargs = session.post.call_args
    assert args == (f"https://manifold.example{INPUTS_BATCH_GATEWAY_PATH}",)
    assert kwargs["json"]["codes"] == ["1416201", "9999999"]
    assert result["1416201"].unit_cost == Decimal("10")
    assert result["1416201"].inputs[0].code == "M001"
    assert isinstance(result["9999999"], CompositionNotFoundError)
