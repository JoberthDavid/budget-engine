"""Instalação de canteiro: quantitativos físicos do orçamento."""

from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, BudgetDomain, BudgetSchedule, CanteiroInstallation, Project

D = Decimal


def installation(catalog_id=1, quantity=2, area="14.640", container="C1", position=1):
    return {
        "catalog_installation_id": catalog_id,
        "installation_code": f"I{catalog_id}",
        "installation_name": f"Instalação {catalog_id}",
        "container_code": container,
        "container_description": f"Contêiner {container}",
        "unit_area_m2": area,
        "quantity": quantity,
        "position": position,
    }


class CanteiroAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC",
            type_system="ON", monetary_base_date="2023-07-01",
        )
        self.url = f"/budgets/{self.budget.pk}/canteiro"

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def put(self, **body):
        return self.client.put(
            self.url, {"manual_segment_length_km": None, "installations": [], **body}, format="json"
        )

    def test_grava_quantidades_e_calcula_areas(self):
        response = self.put(
            manual_segment_length_km="250",
            installations=[installation(1, 2, "14.640"), installation(2, 1, "29.280", "C2", 2),
                           installation(3, 0, "14.640", "C1", 3)],
        )
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual((data["segment_length_km"], data["segment_length_source"]), (D("250.000"), "MANUAL"))
        self.assertEqual(data["cp"], D("2.5"))
        # AC = 2 × 14,64 + 1 × 29,28; AT = AC / 0,5.
        self.assertEqual(data["covered_area_m2"], D("58.560"))
        self.assertEqual(data["land_area_m2"], D("117.12"))
        self.assertEqual([row["quantity"] for row in data["installations"]], [2, 1, 0])
        self.assertIsNone(data["duration_months"])
        self.assertEqual(data["budget_status"], "DRAFT")

        # Gravar de novo substitui as linhas.
        self.assertEqual(self.put(installations=[installation(1, 5)]).status_code, 200)
        self.assertEqual(list(CanteiroInstallation.objects.values_list("quantity", flat=True)), [5])

    def test_extensao_dos_dominios_prevalece_e_ignora_o_sentido(self):
        BudgetDomain.objects.create(budget=self.budget, highway="060", initial_km=D("120"), final_km=D("100"))
        BudgetDomain.objects.create(budget=self.budget, highway="060", initial_km=D("10"), final_km=D("40"))
        response = self.put(manual_segment_length_km="999")
        self.assertEqual(response.data["segment_length_km"], D("50.000"))
        self.assertEqual(response.data["segment_length_source"], "SNV")
        self.assertIsNone(response.data["manual_segment_length_km"])

    def test_prazo_do_cronograma(self):
        BudgetSchedule.objects.create(budget=self.budget, start_month="2024-01-01", duration_months=18)
        self.assertEqual(self.client.get(self.url).data["duration_months"], 18)

    def test_validacoes(self):
        repeated = self.put(installations=[installation(1), installation(1)])
        self.assertEqual(repeated.status_code, 400)
        self.assertIn("repetida", str(repeated.data))
        self.assertEqual(self.put(installations=[installation(1, -1)]).status_code, 400)
        self.assertEqual(self.put(manual_segment_length_km="0").status_code, 400)

    def test_orcamento_finalizado_e_escopo(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.put().status_code, 403)
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.put().status_code, 409)
