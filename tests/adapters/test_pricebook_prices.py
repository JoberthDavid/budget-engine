from decimal import Decimal

import pytest
import requests

from quotations.adapters.pricebook_prices import GATEWAY_PATH, PricebookMaterialPriceAdapter
from quotations.domain.sicro import SicroPriceError


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return self.response


def row(code, price, uf="DF", data_base="2023-07-01", unit="m³"):
    return {
        "generic_item": code,
        "description": f"Material {code}",
        "unit": unit,
        "monetary_value": price,
        "source_file": {"id": 1, "uf": uf, "data_base": data_base},
    }


def adapter(session):
    return PricebookMaterialPriceAdapter(base_url="http://gw/", token="t", session=session)


def test_prices_consulta_o_grupo_ma_na_uf_e_data_base():
    session = FakeSession(FakeResponse(body={"count": 1, "results": [row("M0028", "80.5")]}))

    prices = adapter(session).prices(["M0028", "M0191", "M0028"], uf="df", data_base="2023-07-01")

    url, kwargs = session.calls[0]
    assert url == f"http://gw{GATEWAY_PATH}"
    assert kwargs["params"]["generic_item__in"] == "M0028,M0191"
    assert kwargs["params"]["group"] == "MA"
    assert kwargs["params"]["source_file"] == "2023-07-01"
    assert kwargs["params"]["source_file_uf"] == "DF"
    assert kwargs["headers"]["Authorization"] == "Bearer t"
    assert prices["M0028"].unit_price == Decimal("80.5")
    assert "M0191" not in prices


def test_latest_escolhe_a_data_base_mais_recente():
    session = FakeSession(FakeResponse(body=[
        row("M0028", "60", data_base="2017-01-01"),
        row("M0028", "80", data_base="2023-07-01"),
        row("M00281", "1", data_base="2024-01-01"),
    ]))

    latest = adapter(session).latest("M0028")

    assert (latest.data_base, latest.unit_price) == ("2023-07-01", Decimal("80"))


@pytest.mark.parametrize(
    "session",
    [
        FakeSession(FakeResponse(403, {})),
        FakeSession(FakeResponse(502, {})),
        FakeSession(FakeResponse(200, [{"generic_item": "M1"}])),
        FakeSession(error=requests.ConnectionError()),
    ],
)
def test_erros_viram_sicro_price_error(session):
    with pytest.raises(SicroPriceError):
        adapter(session).prices(["M1"], uf="DF", data_base="2023-07-01")


def test_sem_configuracao():
    with pytest.raises(SicroPriceError):
        PricebookMaterialPriceAdapter(base_url="", token="").latest("M1")
