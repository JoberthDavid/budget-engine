"""13, passo 2: estruturas de composição do orçamento."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.api.abc_views import budget_calculation_request
from app.application.abc_inputs import value_compositions
from app.application.calculate_budget import CalculateBudget
from app.models import Budget, BudgetComposition, BudgetService, Project
from input_values.models import BudgetCompositionStructure
from input_values import structures
from input_values.structures import engine_payload
from quotations.domain.sicro import PricebookError

SICRO = {
    "id": 77,
    "generic_item": "0307731",
    "composition_group": "CO",
    "generic_description": "Aparelho de apoio",
    "unit": "dm³",
    "fic": "0.0000",
    "production": "1.0000000",
    "equipments": [
        {"id": 1, "input_group": "EQ", "generic_item": "E9592", "generic_description": "Caminhão",
         "unit": "h", "input_quantity": "0.0022080", "input_use": "1.000000"},
    ],
    "workmen": [
        {"id": 2, "input_group": "MO", "generic_item": "P9821", "generic_description": "Pedreiro",
         "unit": "h", "input_quantity": "1.0000000"},
    ],
    "materials": [
        {"id": 3, "input_group": "MA", "generic_item": "M0798", "generic_description": "Apoio de neoprene",
         "unit": "dm³", "input_quantity": "1.0000000"},
        {"id": 4, "input_group": "MA", "generic_item": "M0786", "generic_description": "EPS",
         "unit": "m³", "input_quantity": "0.0062700"},
    ],
    "activities": [],
    "transports": [
        {"id": 5, "input_group": "FR", "generic_item": "5914479", "generic_description": "Ferroviário",
         "unit": "tkm", "input_quantity": "0.0010000", "proprietary_item": "M0798"},
    ],
}


class FakeSource:
    def __init__(self):
        self.error = None
        self.calls = []

    def structure(self, code, data_base):
        self.calls.append((code, data_base))
        if self.error:
            raise PricebookError(self.error)
        return dict(SICRO) if code == "0307731" else None


class StructureApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        )
        service = BudgetService.objects.create(
            budget=self.budget, label=1, code="S1", description="S", unit="dm³", quantity=Decimal("2"),
        )
        BudgetComposition.objects.create(
            budget=self.budget, service=service, label=1, composition_id="0307731",
            reference_base_date="2023-07-01", factor=Decimal("1"),
        )
        self.source = FakeSource()
        patcher = patch("input_values.structures.get_composition_source", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:7", "scope": list(scopes), "superuser": True},
        )

    def copy(self, **extra):
        return self.client.post(
            f"/budgets/{self.budget.pk}/composition-structures",
            {"code": "0307731", "reference_base_date": "2023-07-01", **extra},
            format="json",
        )

    def test_copia_do_sicro_sem_mudancas(self):
        response = self.copy(justification="Ajustar consumo")
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(self.source.calls, [("0307731", "2023-07-01")])
        self.assertEqual((body["code"], body["description"], body["unit"]), ("0307731", "Aparelho de apoio", "dm³"))
        self.assertEqual(body["used_by_services"], ["S1"])
        self.assertFalse(body["changed"])
        # Decimais em notação fixa: str(Decimal("0E-7")) daria "0E-7".
        self.assertEqual(structures.decimal_text(Decimal("0E-7")), "0.0000000")
        self.assertEqual(self.client.get(f"/composition-structures/{body['id']}").json()["fic"], "0.0000000")
        self.assertEqual(
            [(item["input_group"], item["code"], item["status"]) for item in body["items"]],
            [("EQ", "E9592", "UNCHANGED"), ("MO", "P9821", "UNCHANGED"), ("MA", "M0798", "UNCHANGED"),
             ("MA", "M0786", "UNCHANGED"), ("FO", "5914479", "UNCHANGED")],
        )
        self.assertEqual(body["updated_by_user_id"], 7)
        # Transporte: o item transportado vem com a cópia (UC-19, passo 3).
        self.assertEqual(body["items"][-1]["proprietary_item"], "M0798")
        self.assertEqual(self.copy().status_code, 409)

    def test_composicao_fora_do_sicro_e_pricebook_fora_do_ar(self):
        response = self.client.post(
            f"/budgets/{self.budget.pk}/composition-structures",
            {"code": "9999999", "reference_base_date": "2023-07-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.source.error = "fora do ar"
        self.assertEqual(self.copy().status_code, 502)

    def test_edita_itens_e_mostra_o_que_mudou(self):
        structure_id = self.copy().json()["id"]
        items = [
            {"input_group": "EQ", "code": "E9592", "quantity": "0.0022080", "input_use": "0.5"},
            {"input_group": "MO", "code": "P9821", "description": "Pedreiro", "unit": "h", "quantity": "1.5"},
            {"input_group": "MA", "code": "M0798", "description": "Apoio", "unit": "dm³", "quantity": "1"},
            {"input_group": "MA", "code": "m1335", "description": "Novo", "unit": "kg", "quantity": "0.2"},
            {"input_group": "FO", "code": "5914479", "quantity": "0.001"},
        ]
        response = self.client.put(
            f"/composition-structures/{structure_id}",
            {"production": "2", "items": items, "justification": "Medição em campo"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["production"], "2.0000000")
        self.assertEqual(body["sicro_production"], "1.0000000")
        status_of = {item["code"]: item["status"] for item in body["items"]}
        self.assertEqual(
            status_of,
            {"E9592": "CHANGED", "P9821": "CHANGED", "M0798": "UNCHANGED", "M1335": "ADDED", "5914479": "UNCHANGED"},
        )
        self.assertEqual([item["code"] for item in body["removed"]], ["M0786"])
        self.assertEqual(body["changed_items"], 4)
        listed = self.client.get(f"/budgets/{self.budget.pk}/composition-structures").json()
        self.assertEqual(listed["results"][0]["changed_items"], 4)

    def test_validacoes_do_put(self):
        structure_id = self.copy().json()["id"]
        url = f"/composition-structures/{structure_id}"
        self.assertEqual(self.client.put(url, {"production": "0"}, format="json").status_code, 400)
        response = self.client.put(
            url, {"items": [{"input_group": "EQ", "code": "E1", "quantity": "1"}]}, format="json"
        )
        self.assertIn("input_use", str(response.json()))
        response = self.client.put(
            url, {"items": [{"input_group": "AX", "code": "0307731", "quantity": "1"}]}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("a si mesma", str(response.json()))

    def test_volta_ao_sicro_e_finalizado_nao_muda(self):
        structure_id = self.copy().json()["id"]
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        url = f"/composition-structures/{structure_id}"
        self.assertEqual(self.client.put(url, {"production": "2"}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(url).status_code, 409)
        self.assertEqual(self.client.get(url).status_code, 200)
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.DRAFT)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(BudgetCompositionStructure.objects.exists())

    def test_revisor_so_le(self):
        self.copy()
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(f"/budgets/{self.budget.pk}/composition-structures").status_code, 200)
        self.assertEqual(self.copy().status_code, 403)

    def test_payload_no_formato_do_composition_engine(self):
        structure = BudgetCompositionStructure.objects.get(pk=self.copy().json()["id"])
        payload = engine_payload(structure)
        self.assertEqual(payload["generic_item"], "0307731")
        self.assertEqual(payload["production"], "1.0000000")
        self.assertEqual([item["generic_item"] for item in payload["materials"]], ["M0798", "M0786"])
        self.assertEqual(payload["equipments"][0]["input_use"], "1.000000")
        self.assertEqual(payload["workmen"][0]["input_use"], None)
        self.assertEqual(payload["transports"][0]["input_group"], "FO")


class FakeCalculator:
    def __init__(self):
        self.calls = []

    def calculate(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(unit_cost=Decimal("10"))


class StructureCalculationTests(TestCase):
    def setUp(self):
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        )
        service = BudgetService.objects.create(
            budget=self.budget, label=1, code="S1", description="S", unit="m", quantity=Decimal("2"),
        )
        for label, base in enumerate(("2023-07-01", "2024-01-01"), start=1):
            BudgetComposition.objects.create(
                budget=self.budget, service=service, label=label, composition_id="0307731",
                reference_base_date=base, factor=Decimal("1"),
            )
        self.budget.refresh_from_db()
        BudgetCompositionStructure.objects.create(
            budget=self.budget, code="1416201", reference_base_date="2023-07-01", production=Decimal("1"),
        )

    def test_estrutura_vai_so_nas_composicoes_da_mesma_data_base(self):
        calculator = FakeCalculator()
        CalculateBudget(calculator).execute(budget_calculation_request(self.budget))
        by_base = {call["reference_base_date"]: call for call in calculator.calls}
        self.assertEqual([item["generic_item"] for item in by_base["2023-07-01"]["compositions"]], ["1416201"])
        self.assertNotIn("compositions", by_base["2024-01-01"])

    def test_curva_abc_leva_a_estrutura_e_nao_usa_o_cache(self):
        calls = []

        def value_inputs(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(composition_id=kwargs["composition_id"])

        cache = SimpleNamespace(get_many=lambda keys: self.fail("leu o cache"),
                                save_many=lambda valued: self.fail("gravou no cache"))
        value_compositions(budget_calculation_request(self.budget), SimpleNamespace(value_inputs=value_inputs), cache)
        by_base = {call["reference_base_date"]: call for call in calls}
        self.assertIn("compositions", by_base["2023-07-01"])
        self.assertNotIn("compositions", by_base["2024-01-01"])
