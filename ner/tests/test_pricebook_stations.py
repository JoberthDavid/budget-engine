from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from ner.adapters.pricebook_stations import GATEWAY_PATH, PricebookStationAdapter
from ner.domain.station_provider import StationProviderError
from ner.models import MowingWorkloadCalculation

ROW = {
    "id": 1,
    "code": "967000",
    "name": "Rio Branco",
    "municipality": "Rio Branco",
    "state": "AC",
    "operator": "INMET",
    "latitude": "-9.975833",
    "longitude": "-67.800000",
    "nd": "0.037440",
    "nere": "5.80",
    "norm_reference": "DNIT 182/2018 - PRO",
}


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, headers, timeout):
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        return self.response


def adapter(session, **kwargs):
    return PricebookStationAdapter(
        base_url=kwargs.get("base_url", "http://manifold/"),
        token=kwargs.get("token", "service-token"),
        session=session,
    )


class PricebookStationAdapterTests(SimpleTestCase):
    def test_le_as_estacoes_pelo_gateway_com_o_token_de_servico(self):
        session = FakeSession(FakeResponse(body=[ROW, {**ROW, "code": "1", "nd": None}]))

        stations = adapter(session).list_stations()

        url, headers = session.calls[0]
        self.assertEqual(url, f"http://manifold{GATEWAY_PATH}")
        self.assertEqual(headers["Authorization"], "Bearer service-token")
        self.assertEqual(stations[0].code, "967000")
        self.assertEqual((stations[0].nere, stations[0].nd), (Decimal("5.80"), Decimal("0.037440")))
        self.assertEqual(stations[0].latitude, Decimal("-9.975833"))
        self.assertIsNone(stations[1].nd)

    def test_aceita_resposta_paginada(self):
        stations = adapter(FakeSession(FakeResponse(body={"results": [ROW]}))).list_stations()
        self.assertEqual([s.code for s in stations], ["967000"])

    def test_erros(self):
        cases = [
            (FakeSession(error=requests.ConnectionError()), "Não foi possível"),
            (FakeSession(FakeResponse(403, {})), "recusou o token"),
            (FakeSession(FakeResponse(502, {})), "HTTP 502"),
            (FakeSession(FakeResponse(body=[{"code": "1"}])), "fora do contrato"),
            (FakeSession(FakeResponse(body=ValueError())), "fora do contrato"),
        ]
        for session, message in cases:
            with self.subTest(message=message), self.assertRaisesMessage(StationProviderError, message):
                adapter(session).list_stations()

    def test_sem_configuracao(self):
        with self.assertRaisesMessage(StationProviderError, "MANIFOLD_API_TOKEN"):
            adapter(FakeSession(), token="").list_stations()


class StationsUnavailableAPITests(TestCase):
    def test_calculo_sem_estacoes_responde_503_sem_gravar(self):
        client = APIClient()
        client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": ["ner:calculations:create"]},
        )
        with patch(
            "ner.adapters.pricebook_stations.PricebookStationAdapter.list_stations",
            side_effect=StationProviderError("Estações indisponíveis no pricebook-engine (HTTP 502)."),
        ):
            response = client.post(
                "/ner/calculations",
                {"latitude": "-15.78", "longitude": "-47.93", "station_count": 5, "adjustment": 0},
                format="json",
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("pricebook-engine", response.json()["detail"])
        self.assertEqual(MowingWorkloadCalculation.objects.count(), 0)
