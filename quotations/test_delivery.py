"""UC-8b: frete da cotação até a obra e preço posto na obra."""

from decimal import Decimal

from django.test import SimpleTestCase

from app.models import Budget, BudgetComposition, BudgetService
from quotations.domain.delivery import (
    MaterialTransport,
    RouteSuggestion,
    TransportOption,
    delivery,
    suggest_route,
)
from quotations.test_api import QuotationAPITestBase
from transports.domain.report import TransportFactor
from transports.models import ServiceTransportRoute

D = Decimal

SAND = MaterialTransport(
    code="M0028",
    unit="m³",
    mass_per_unit=D("1.5"),
    data_base="2023-07-01",
    substituted=False,
    transports={
        "LN": TransportOption("LN", "5914359", "Transporte em leito natural", "tkm"),
        "PV": TransportOption("PV", "5914374", "Transporte em rodovia pavimentada", "tkm"),
    },
)
PRICES = {"5914359": D("2.00"), "5914374": D("1.00")}


def km(ln="0", rp="0", pv="0", fo="0"):
    return {"LN": D(ln), "RP": D(rp), "PV": D(pv), "FO": D(fo)}


class DeliveryDomainTests(SimpleTestCase):
    def test_frete_pelas_composicoes_de_transporte_e_massa(self):
        result = delivery(
            own_km=km(ln="10", pv="50"), destination="Obra", suggestion=None, sicro_unit="m³",
            material=SAND, prices=PRICES, base_price=D("80"),
        )
        self.assertEqual(result.source, "QUOTATION")
        # 10 km × 2,00 + 50 km × 1,00 = 70,00 R$/t; × 1,5 t/m³ = 105,00 R$/m³.
        self.assertEqual(result.cost_per_ton, D("70.0000"))
        self.assertEqual(result.cost_per_unit, D("105.0000"))
        self.assertEqual(result.delivered_unit_price, D("185.0000"))
        self.assertEqual([(line.via, line.cost_per_ton) for line in result.lines],
                         [("LN", D("20.0000")), ("PV", D("50.0000"))])
        self.assertIsNone(result.error)

    def test_material_em_tonelada_dispensa_a_massa(self):
        result = delivery(
            own_km=km(pv="10"), destination="", suggestion=None, sicro_unit="t",
            material=SAND, prices=PRICES, base_price=D("50"),
        )
        self.assertEqual(result.mass_per_unit, D("1"))
        self.assertEqual(result.delivered_unit_price, D("60.0000"))

    def test_sem_km_usa_a_rota_do_orcamento(self):
        suggestion = RouteSuggestion("Areal", "Obra", km(pv="20"), services=2)
        result = delivery(
            own_km=km(), destination="", suggestion=suggestion, sicro_unit="m³",
            material=SAND, prices=PRICES, base_price=D("80"),
        )
        self.assertEqual(result.source, "BUDGET")
        self.assertEqual(result.destination, "Obra")
        self.assertEqual(result.cost_per_unit, D("30.0000"))

    def test_mensagens(self):
        no_route = delivery(own_km=km(), destination="", suggestion=None, sicro_unit="m³",
                            material=SAND, prices=PRICES, base_price=D("80"))
        self.assertIsNone(no_route.source)
        self.assertIn("Sem distância", no_route.error)

        no_mass = delivery(own_km=km(pv="1"), destination="", suggestion=None, sicro_unit="m³",
                           material=None, prices=PRICES, base_price=D("80"))
        self.assertIn("Massa por unidade", no_mass.error)

        no_via = delivery(own_km=km(rp="5"), destination="", suggestion=None, sicro_unit="m³",
                          material=SAND, prices=PRICES, base_price=D("80"))
        self.assertIn("revestimento primário", no_via.error)

        no_price = delivery(own_km=km(pv="5"), destination="", suggestion=None, sicro_unit="m³",
                            material=SAND, prices={}, base_price=D("80"))
        self.assertIn("5914374", no_price.error)

        no_base = delivery(own_km=km(pv="5"), destination="", suggestion=None, sicro_unit="m³",
                           material=SAND, prices=PRICES, base_price=None, base_price_problem="sem índice")
        self.assertEqual(no_base.cost_per_unit, D("7.5000"))
        self.assertIsNone(no_base.delivered_unit_price)
        self.assertEqual(no_base.error, "sem índice")

    def test_rota_sugerida_ponderada_pela_massa(self):
        suggestion = suggest_route([
            (D("10"), "Areal A", "Obra 1", km(pv="10")),
            (D("30"), "Areal B", "Obra 2", km(ln="4", pv="30")),
            (D("50"), "Sem rota", "", km()),
        ])
        # PV: (10×10 + 30×30) / 40 = 25; LN: 30×4 / 40 = 3.
        self.assertEqual(suggestion.km["PV"], D("25.000"))
        self.assertEqual(suggestion.km["LN"], D("3.000"))
        self.assertEqual((suggestion.origin, suggestion.destination, suggestion.services), ("Areal B", "Obra 2", 2))
        self.assertIsNone(suggest_route([(D("1"), "", "", km())]))


class BudgetQuotationDeliveryAPITests(QuotationAPITestBase):
    def setUp(self):
        super().setUp()
        self.masses.table["M0028"] = SAND
        self.engine.prices.update(PRICES)
        quotation_id = self.create().json()["id"]  # 88,00 em 05/2024 → 80,00 em 07/2023
        self.link_id = self.client.post(self.url(), {"quotation_id": quotation_id}, format="json").json()["id"]

    def url(self, link_id=None):
        base = f"/budgets/{self.budget.pk}/quotations"
        return f"{base}/{link_id}" if link_id else base

    def transport(self, body=None):
        body = body or self.client.get(self.url()).json()
        return body["results"][0]["transport"]

    def test_km_da_cotacao_e_preco_posto_na_obra(self):
        response = self.client.patch(
            self.url(self.link_id),
            {"destination": "Canteiro BR-060", "km": {"LN": "10", "PV": "50"}},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        transport = self.transport(response.json())

        self.assertEqual(transport["source"], "QUOTATION")
        self.assertEqual(transport["destination"], "Canteiro BR-060")
        self.assertEqual(transport["km"], {"LN": "10.000", "RP": "0.000", "PV": "50.000", "FO": "0.000"})
        self.assertEqual(transport["mass_per_unit"], "1.5")
        self.assertEqual(transport["cost_per_ton"], "70.0000")
        self.assertEqual(transport["cost_per_unit"], "105.0000")
        self.assertEqual(transport["delivered_unit_price"], "185.0000")
        self.assertEqual([line["transport_code"] for line in transport["lines"]], ["5914359", "5914374"])
        # Custo das composições de transporte no contexto do orçamento,
        # com a estrutura do analítico de onde veio o transporte.
        self.assertIn(("5914374", "2023-07-01"), self.engine.price_calls)
        self.assertEqual(self.masses.calls[-1], (("M0028",), "2023-07-01"))

    def test_sem_km_usa_a_rota_do_material_no_orcamento(self):
        service = BudgetService.objects.create(
            budget=self.budget, code="S1", description="Concreto", unit="m³", quantity=D("10")
        )
        BudgetComposition.objects.create(
            budget=self.budget, service=service, composition_id="C1",
            reference_base_date="2023-07-01", factor=D("1"),
        )
        self.engine.factors["C1"] = [
            TransportFactor("M0028", "Areia média", "m³", "MA", "PV", "5914374", "Transporte", "tkm", D("1.5")),
        ]
        ServiceTransportRoute.objects.create(
            service=service, item_code="M0028", origin="Areal", destination="Obra", km_pv=D("20")
        )

        transport = self.transport()
        self.assertEqual(transport["source"], "BUDGET")
        self.assertEqual(transport["suggestion"]["km"]["PV"], "20.000")
        self.assertEqual(transport["applied"]["destination"], "Obra")
        self.assertEqual(transport["cost_per_unit"], "30.0000")
        self.assertEqual(transport["delivered_unit_price"], "110.0000")

    def test_sem_rota_e_sem_massa(self):
        transport = self.transport()
        self.assertIsNone(transport["source"])
        self.assertIn("Sem distância", transport["error"])

        self.masses.error = "pricebook fora do ar"
        self.client.patch(self.url(self.link_id), {"km": {"PV": "5"}}, format="json")
        body = self.client.get(self.url()).json()
        self.assertIn("pricebook fora do ar", body["transport_error"])
        self.assertIn("Massa por unidade", self.transport(body)["error"])

    def test_unidade_diferente_sem_conversao_nao_soma_o_frete(self):
        self.client.delete(self.url(self.link_id))
        quotation_id = self.create(material_code="M0028", unit="t", unit_price="60.00").json()["id"]
        self.client.post(self.url(), {"quotation_id": quotation_id}, format="json")
        link_id = self.client.get(self.url()).json()["results"][0]["id"]

        transport = self.transport(
            self.client.patch(self.url(link_id), {"km": {"PV": "10"}}, format="json").json()
        )
        self.assertEqual(transport["cost_per_unit"], "15.0000")
        self.assertIsNone(transport["delivered_unit_price"])
        self.assertIn("conversão de t para m³", transport["error"])

    def test_validacao_e_orcamento_finalizado(self):
        self.assertEqual(
            self.client.patch(self.url(self.link_id), {"km": {"XX": "1"}}, format="json").status_code, 400
        )
        self.assertEqual(
            self.client.patch(self.url(self.link_id), {"km": {"PV": "-1"}}, format="json").status_code, 400
        )
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(
            self.client.patch(self.url(self.link_id), {"km": {"PV": "1"}}, format="json").status_code, 409
        )
