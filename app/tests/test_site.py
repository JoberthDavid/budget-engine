"""Ponto do canteiro de obras: um só por orçamento (canteiro, asfálticos e NER)."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, Project
from app.tests.test_canteiro_api import FakeCatalog, installation
from ner.models import BudgetMowingWorkload
from ner.tests.stations import station, use_stations

D = Decimal


class SitePointTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "superuser": True, "scope": [
                "budgets:budgets:read", "budgets:budgets:update", "ner:calculations:create",
            ]},
        )
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON",
            monetary_base_date="2023-07-01",
        )
        patcher = patch("app.api.canteiro_views.get_canteiro_catalog", return_value=FakeCatalog())
        patcher.start()
        self.addCleanup(patcher.stop)
        # ST1 fica perto de -15.1 e ST5 de -15.5: o NER muda com o ponto.
        use_stations(self, [station(i, nere=str(i + 1)) for i in range(1, 6)])

    def canteiro(self, **site):
        response = self.client.put(
            f"/budgets/{self.budget.pk}/canteiro", {"installations": [installation()], **site}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def link_ner(self, latitude):
        response = self.client.post("/ner/calculations", {
            "latitude": latitude, "longitude": "-47.900000", "station_count": 2, "adjustment": 0,
            "location_name": "Cálculo", "location_description": "",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        calculation = response.json()
        response = self.client.put(
            f"/budgets/{self.budget.pk}/ner", {"calculation_id": calculation["id"]}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        return calculation

    def test_canteiro_grava_e_mostra_o_ponto(self):
        body = self.canteiro()
        self.assertIsNone(body["site_latitude"])
        body = self.canteiro(site_latitude="-15.780000", site_longitude="-47.930000")
        self.assertEqual((body["site_latitude"], body["site_longitude"]), ("-15.780000", "-47.930000"))
        detail = self.client.get(f"/budgets/{self.budget.pk}").json()
        self.assertEqual((detail["site_latitude"], detail["site_longitude"]), ("-15.780000", "-47.930000"))
        # Sem os campos, o ponto fica como está.
        self.assertEqual(self.canteiro()["site_latitude"], "-15.780000")

    def test_latitude_sem_longitude(self):
        response = self.client.put(
            f"/budgets/{self.budget.pk}/canteiro",
            {"installations": [], "site_latitude": "-15.7"}, format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_vincular_o_ner_leva_o_ponto_para_o_local_do_calculo(self):
        self.link_ner("-15.100000")
        self.budget.refresh_from_db()
        self.assertEqual((self.budget.site_latitude, self.budget.site_longitude), (D("-15.100000"), D("-47.900000")))

    def test_mudar_o_ponto_recalcula_o_ner_vinculado(self):
        first = self.link_ner("-15.100000")
        body = self.canteiro(site_latitude="-15.500000", site_longitude="-47.900000")
        workload = BudgetMowingWorkload.objects.select_related("calculation", "location").get(budget=self.budget)
        self.assertNotEqual(workload.calculation_id, first["id"])
        self.assertEqual((workload.location.latitude, workload.location.longitude), (D("-15.500000"), D("-47.900000")))
        self.assertEqual(workload.calculation.station_count, 2)
        self.assertNotEqual(workload.calculation.ner, first["ner"])
        self.assertIn("NER recalculado no ponto do canteiro", " ".join(body["site_messages"]))

        # O mesmo ponto não recalcula de novo.
        body = self.canteiro(site_latitude="-15.500000", site_longitude="-47.900000")
        self.assertNotIn("site_messages", body)
        self.assertEqual(BudgetMowingWorkload.objects.get(budget=self.budget).calculation_id, workload.calculation_id)


class SiteMapTests(SitePointTests):
    def test_mapa_com_canteiro_estacoes_do_ner_e_origens(self):
        class FakePrices:
            def origins(self):
                return [
                    SimpleNamespace(id=1, name="REGAP", kind="refinaria", municipality="Betim", uf="MG",
                                    latitude=D("-19.977100"), longitude=D("-44.095700"), active=True),
                    SimpleNamespace(id=2, name="Sem coordenadas", kind="distribuidora", municipality="", uf="GO",
                                    latitude=None, longitude=None, active=True),
                    SimpleNamespace(id=3, name="Inativa", kind="distribuidora", municipality="", uf="GO",
                                    latitude=D("-16"), longitude=D("-49"), active=False),
                ]

        url = f"/budgets/{self.budget.pk}/site-map"
        with patch("asphalt.application.get_asphalt_prices", return_value=FakePrices()):
            body = self.client.get(url).json()
            self.assertEqual(body["site"], {"latitude": None, "longitude": None})
            self.assertIsNone(body["ner"])
            self.assertEqual([(item["id"], item["straight_km"]) for item in body["origins"]], [(1, None)])

            self.link_ner("-15.100000")
            body = self.client.get(url).json()
        self.assertEqual(body["site"], {"latitude": "-15.100000", "longitude": "-47.900000"})
        self.assertEqual(body["ner"]["latitude"], "-15.100000")
        self.assertEqual(len(body["ner"]["stations"]), 2)
        self.assertEqual(body["origins"][0]["kind"], "refinaria")
        self.assertIsNotNone(body["origins"][0]["straight_km"])

    def test_sem_pricebook_o_mapa_vem_sem_origens(self):
        from quotations.domain.sicro import PricebookError

        class Down:
            def origins(self):
                raise PricebookError("fora do ar")

        with patch("asphalt.application.get_asphalt_prices", return_value=Down()):
            body = self.client.get(f"/budgets/{self.budget.pk}/site-map").json()
        self.assertEqual(body["origins"], [])
        self.assertIn("fora do ar", body["messages"][0])
