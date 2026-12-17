from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.application.calculate_budget import CalculateBudget
from app.models import (
    Budget,
    BudgetComposition,
    BudgetSchedule,
    BudgetScheduleDistribution,
    BudgetService,
    Project,
)
from app.tests.test_abc_api import FakeBDIProvider, FakeCalculator
from bdi.models import BDI, BDIMethod, BudgetBDI


class BudgetScheduleAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project,
            source_file_uf="DF",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2023-07-01",
        )
        bdi = BDI.objects.create(name="BDI", slug="bdi", method=BDIMethod.objects.create(method="SICRO"))
        link = BudgetBDI.objects.create(budget=self.budget, bdi=bdi)
        self.s1 = BudgetService.objects.create(
            budget=self.budget, code="S1", description="Serviço 1", unit="m", quantity=Decimal("100")
        )
        self.s2 = BudgetService.objects.create(
            budget=self.budget, code="S2", description="Serviço 2", unit="m", quantity=Decimal("2")
        )
        # S1: 0,17 × 100 = 17,00 com BDI 1,25 → 21,25; 80 × 0,5 × 100 = 4.000,00 sem BDI.
        self.add(self.s1, "1416201", "1", bdi=link)
        self.add(self.s1, "0307731", "0.5")
        # S2: 0,17 × 10 × 2 = 3,40 sem BDI.
        self.add(self.s2, "1416201", "10")
        patcher = patch(
            "app.api.schedule_views.get_calculate_budget",
            return_value=CalculateBudget(FakeCalculator(), FakeBDIProvider()),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def add(self, service, code, factor, bdi=None):
        return BudgetComposition.objects.create(
            budget=self.budget,
            service=service,
            composition_id=code,
            reference_base_date="2023-07-01",
            factor=Decimal(factor),
            budget_bdi=bdi,
        )

    def url(self):
        return f"/budgets/{self.budget.pk}/schedule"

    def put(self, payload):
        return self.client.put(self.url(), payload, format="json")

    def test_orcamento_sem_cronograma(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["schedule"])
        self.assertEqual(response.json()["budget_status"], "DRAFT")

    def test_cria_com_distribuicao_uniforme_e_valores_do_preco_com_bdi(self):
        response = self.put({"duration_months": 3, "start_month": "2027-12-15"})
        self.assertEqual(response.status_code, 200, response.content)
        schedule = response.json()["schedule"]

        self.assertEqual(schedule["start_month"], "2027-12-01")
        self.assertEqual([m["label"] for m in schedule["months"]], ["DEZ/27", "JAN/28", "FEV/28"])

        s1 = schedule["services"][0]
        self.assertEqual(s1["total_value"], "4021.25")
        self.assertEqual(s1["percentages"], ["33.3333", "33.3333", "33.3334"])
        self.assertEqual(s1["values"], ["1340.42", "1340.42", "1340.41"])
        self.assertFalse(s1["default_distribution"])

        totals = schedule["totals"]
        self.assertEqual(totals["total_value"], "4024.65")
        self.assertEqual(totals["accumulated_percentages"][-1], "100.0000")
        self.assertEqual(totals["accumulated_values"][-1], "4024.65")
        self.assertEqual(BudgetScheduleDistribution.objects.count(), 6)

    def test_grava_distribuicao_informada_e_mantem_a_dos_outros(self):
        self.put({"duration_months": 2, "start_month": "2027-01"})
        response = self.put(
            {
                "duration_months": 2,
                "start_month": "2027-01-01",
                "distributions": [{"service_id": self.s2.pk, "percentages": ["100", "0"]}],
            }
        )
        self.assertEqual(response.status_code, 200, response.content)
        services = response.json()["schedule"]["services"]
        self.assertEqual(services[0]["percentages"], ["50.0000", "50.0000"])
        self.assertEqual(services[1]["percentages"], ["100.0000", "0.0000"])
        self.assertEqual(services[1]["values"], ["3.40", "0.00"])

    def test_mudar_o_prazo_volta_a_distribuicao_uniforme(self):
        self.put(
            {
                "duration_months": 2,
                "start_month": "2027-01-01",
                "distributions": [{"service_id": self.s1.pk, "percentages": ["70", "30"]}],
            }
        )
        response = self.put({"duration_months": 4, "start_month": "2027-01-01"})
        self.assertEqual(
            response.json()["schedule"]["services"][0]["percentages"],
            ["25.0000"] * 4,
        )

    def test_soma_diferente_de_100_responde_400(self):
        response = self.put(
            {
                "duration_months": 2,
                "start_month": "2027-01-01",
                "distributions": [{"service_id": self.s1.pk, "percentages": ["70", "20"]}],
            }
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("somam 90 %", response.json()["detail"])
        self.assertFalse(BudgetSchedule.objects.exists())

    def test_servico_de_outro_orcamento_responde_400(self):
        other = Budget.objects.create(
            project=self.budget.project, source_file_uf="DF", methodology="SC",
            type_system="ON", monetary_base_date="2023-07-01",
        )
        service = BudgetService.objects.create(
            budget=other, code="X", description="X", unit="m", quantity=Decimal("1")
        )
        response = self.put(
            {
                "duration_months": 1,
                "start_month": "2027-01-01",
                "distributions": [{"service_id": service.pk, "percentages": ["100"]}],
            }
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("não pertence", response.json()["detail"])

    def test_servico_novo_aparece_com_distribuicao_uniforme(self):
        self.put({"duration_months": 2, "start_month": "2027-01-01"})
        s3 = BudgetService.objects.create(
            budget=self.budget, code="S3", description="Serviço 3", unit="m", quantity=Decimal("1")
        )
        self.add(s3, "1416201", "1")
        services = self.client.get(self.url()).json()["schedule"]["services"]
        self.assertTrue(services[2]["default_distribution"])
        self.assertEqual(services[2]["values"], ["0.09", "0.08"])

    def test_sem_calculo_vem_sem_valores_e_com_issues(self):
        self.put({"duration_months": 2, "start_month": "2027-01-01"})
        self.add(self.s2, "9999999", "1")
        body = self.client.get(self.url()).json()
        self.assertIsNone(body["schedule"]["totals"])
        self.assertIsNone(body["schedule"]["services"][0]["values"])
        self.assertTrue(body["issues"])

    def test_orcamento_finalizado_responde_409(self):
        self.put({"duration_months": 2, "start_month": "2027-01-01"})
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.put({"duration_months": 3, "start_month": "2027-01-01"}).status_code, 409)
        self.assertEqual(self.client.delete(self.url()).status_code, 409)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_excluir_cronograma(self):
        self.put({"duration_months": 2, "start_month": "2027-01-01"})
        self.assertEqual(self.client.delete(self.url()).status_code, 204)
        self.assertFalse(BudgetSchedule.objects.exists())
        self.assertFalse(BudgetScheduleDistribution.objects.exists())

    def test_excluir_servico_apaga_a_distribuicao_dele(self):
        self.put({"duration_months": 2, "start_month": "2027-01-01"})
        self.s2.compositions.all().delete()
        self.s2.delete()
        self.assertEqual(BudgetScheduleDistribution.objects.count(), 2)

    def test_escopo_de_leitura_nao_altera(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.put({"duration_months": 2, "start_month": "2027-01-01"}).status_code, 403)
