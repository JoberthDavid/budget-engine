from types import SimpleNamespace

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, Project
from ner.models import BudgetMowingWorkload
from ner.tests.stations import station, use_stations


class BudgetNERAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate(
            "ner:calculations:create",
            "budgets:budgets:read",
            "budgets:budgets:update",
            "budgets:budgets:delete",
        )

        use_stations(self, [station(i) for i in range(1, 6)])

        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project,
            source_file_uf="DF",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2017-01-01",
        )
        self.calculation = self.create_calculation("Trecho A")

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def create_calculation(self, name):
        response = self.client.post(
            "/ner/calculations",
            {
                "latitude": "-15.780000",
                "longitude": "-47.930000",
                "station_count": 3,
                "adjustment": 0,
                "location_name": name,
                "location_description": "",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def url(self):
        return f"/budgets/{self.budget.pk}/ner"

    def test_orcamento_sem_ner(self):
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["calculation"])
        self.assertIsNone(self.client.get(f"/budgets/{self.budget.pk}").json()["ner"])

    def test_vincula_consulta_e_troca(self):
        response = self.client.put(self.url(), {"calculation_id": self.calculation["id"]}, format="json")

        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["calculation"]["id"], self.calculation["id"])
        self.assertEqual(data["calculation"]["location"]["name"], "Trecho A")
        self.assertEqual(len(data["calculation"]["stations"]), 3)

        detail = self.client.get(f"/budgets/{self.budget.pk}").json()
        self.assertEqual(detail["ner"]["calculation_id"], self.calculation["id"])
        self.assertEqual(detail["ner"]["ner"], self.calculation["ner"])
        self.assertEqual(detail["ner"]["location_name"], "Trecho A")
        self.assertEqual(detail["ner"]["calculation"]["id"], self.calculation["id"])
        self.assertEqual(
            detail["ner"]["calculation"]["location"]["latitude"],
            "-15.780000",
        )
        self.assertEqual(
            len(detail["ner"]["calculation"]["stations"]),
            3,
        )
        self.assertEqual(
            detail["ner"]["calculation"]["stations"][0]["station_code"],
            self.calculation["stations"][0]["station_code"],
        )

        other = self.create_calculation("Trecho B")
        response = self.client.put(self.url(), {"calculation_id": other["id"]}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(BudgetMowingWorkload.objects.count(), 1)
        workload = BudgetMowingWorkload.objects.get()
        self.assertEqual(workload.calculation_id, other["id"])
        self.assertEqual(workload.location.name, "Trecho B")

    def test_desvincula(self):
        self.client.put(self.url(), {"calculation_id": self.calculation["id"]}, format="json")

        response = self.client.delete(self.url())

        self.assertEqual(response.status_code, 204)
        self.assertFalse(BudgetMowingWorkload.objects.exists())

    def test_calculo_inexistente(self):
        response = self.client.put(self.url(), {"calculation_id": 9999}, format="json")

        self.assertEqual(response.status_code, 400)

    def test_orcamento_finalizado_nao_muda(self):
        self.budget.status = Budget.Status.FINALIZED
        self.budget.save()

        response = self.client.put(self.url(), {"calculation_id": self.calculation["id"]}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.delete(self.url()).status_code, 409)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_excluir_orcamento_rascunho_leva_o_vinculo(self):
        self.client.put(self.url(), {"calculation_id": self.calculation["id"]}, format="json")

        response = self.client.delete(f"/budgets/{self.budget.pk}")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(BudgetMowingWorkload.objects.exists())

    def test_vincular_exige_escopo_de_alteracao(self):
        self.authenticate("budgets:budgets:read")

        response = self.client.put(self.url(), {"calculation_id": self.calculation["id"]}, format="json")

        self.assertEqual(response.status_code, 403)
