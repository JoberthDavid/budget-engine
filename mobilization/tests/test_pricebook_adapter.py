from decimal import Decimal

from django.test import SimpleTestCase

from mobilization.adapters.pricebook_equipment import PricebookEquipmentPriceAdapter
from quotations.domain.sicro import PricebookError


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, params, headers, timeout):
        self.calls.append((url, params))
        return self.response


def row(code, classification, value):
    return {
        "generic_item": code,
        "description": f"Equipamento {code}",
        "classification": classification,
        "monetary_value": value,
        "source_file": {"uf": "DF", "data_base": "2023-07-01"},
    }


class PricebookEquipmentPriceAdapterTests(SimpleTestCase):
    def adapter(self, response):
        session = FakeSession(response)
        return PricebookEquipmentPriceAdapter(base_url="http://gw", token="t", session=session), session

    def test_separa_chp_e_chi_e_filtra_pelo_contexto_do_orcamento(self):
        adapter, session = self.adapter(
            FakeResponse(200, {"results": [row("E9665", "PR", "374.0850"), row("E9665", "IM", "121.0168")]})
        )
        prices = adapter.prices(["E9665", "E9666"], uf="df", data_base="2023-07-01", type_system="ON")
        self.assertEqual(prices["E9665"].productive_price, Decimal("374.0850"))
        self.assertEqual(prices["E9665"].unproductive_price, Decimal("121.0168"))
        self.assertNotIn("E9666", prices)
        url, params = session.calls[0]
        self.assertTrue(url.endswith("/buscar-valores-monetarios/"))
        self.assertEqual(params["generic_item__in"], "E9665,E9666")
        self.assertEqual((params["group"], params["source_file_uf"], params["type_system"]), ("EQ", "DF", "ON"))

    def test_erro_do_gateway_vira_pricebook_error(self):
        adapter, _ = self.adapter(FakeResponse(502, {}))
        with self.assertRaises(PricebookError):
            adapter.prices(["E9665"], uf="DF", data_base="2023-07-01", type_system="ON")
