"""13, passo 3: finalização do orçamento."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.application.calculate_budget import CalculateBudget
from app.models import Budget, BudgetComposition, BudgetService, Project
from app.ports.composition_calculator import ValuedComposition, ValuedInput
from input_values.models import BudgetCompositionStructure, BudgetFinalization, BudgetInputValue
from quotations.domain.sicro import PricebookError
from work_plans.models import WorkPlan

AUX = {
    "generic_item": "5914655",
    "generic_description": "Auxiliar",
    "unit": "t",
    "fic": "0",
    "production": "1",
    "materials": [{"input_group": "MA", "generic_item": "M0786", "generic_description": "EPS",
                   "unit": "m³", "input_quantity": "2"}],
}
ROOT = {
    "generic_item": "0307731",
    "generic_description": "Aparelho de apoio",
    "unit": "dm³",
    "fic": "0",
    "production": "1",
    "equipments": [{"input_group": "EQ", "generic_item": "E9592", "generic_description": "Caminhão",
                    "unit": "h", "input_quantity": "1", "input_use": "1"}],
    "materials": [{"input_group": "MA", "generic_item": "M0798", "generic_description": "Neoprene",
                   "unit": "dm³", "input_quantity": "1"}],
    "transports": [{"input_group": "TF", "generic_item": "5914655", "generic_description": "Auxiliar",
                    "unit": "t", "input_quantity": "1"},
                   {"input_group": "FR", "generic_item": "9999999", "generic_description": "Fora do SICRO",
                    "unit": "tkm", "input_quantity": "1"}],
}


class Pricebook:
    """SICRO do dia: preços e estruturas que mudam depois da finalização."""

    def __init__(self):
        self.prices = {("M0798", ""): Decimal("100"), ("M0786", ""): Decimal("10"),
                       ("E9592", "PR"): Decimal("50"), ("E9592", "IM"): Decimal("20")}
        self.structure_calls = []
        self.error = None

    def structures(self, codes, data_base):
        self.structure_calls.append((tuple(sorted(codes)), data_base))
        if self.error:
            raise PricebookError(self.error)
        known = {"0307731": ROOT, "5914655": AUX}
        return {code: dict(known[code]) for code in codes if code in known}

    def price(self, code, classification, input_values):
        for item in input_values:
            if item.code == code and (item.classification or "") == classification:
                return item.value
        return self.prices[(code, classification)]

    def unit_cost(self, input_values):
        # 0307731 = M0798 + E9592 (PR) + 2 × M0786 (pela auxiliar).
        return (self.price("M0798", "", input_values) + self.price("E9592", "PR", input_values)
                + 2 * self.price("M0786", "", input_values))

    def calculate(self, **kwargs):
        return SimpleNamespace(unit_cost=self.unit_cost(kwargs.get("input_values", ())))

    def value_inputs(self, **kwargs):
        values = kwargs.get("input_values", ())

        def material(code, quantity):
            price = self.price(code, "", values)
            return ValuedInput("MA", code, code, "un", Decimal(quantity), price, None, None, None, None,
                               price * Decimal(quantity))

        inputs = (
            material("M0798", "1"),
            material("M0786", "2"),
            ValuedInput("EQ", "E9592", "Caminhão", "h", Decimal("1"), None, Decimal("1"), Decimal("0"),
                        self.price("E9592", "PR", values), self.price("E9592", "IM", values), Decimal("0")),
        )
        cost = self.unit_cost(values)
        return ValuedComposition(kwargs["composition_id"], kwargs["reference_base_date"], cost, cost,
                                 Decimal("0"), Decimal("0"), inputs)


class FinalizationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:7", "scope": ["budgets:budgets:read", "budgets:budgets:update", "budgets:calculate"], "superuser": True},
        )
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON",
            monetary_base_date="2017-01-01", status=Budget.Status.ACTIVE,
        )
        service = BudgetService.objects.create(
            budget=self.budget, label=1, code="S1", description="S", unit="dm³", quantity=Decimal("2"),
        )
        BudgetComposition.objects.create(
            budget=self.budget, service=service, label=1, composition_id="0307731",
            reference_base_date="2023-07-01", factor=Decimal("1"),
        )
        self.plan = WorkPlan.objects.create(budget=self.budget, name="2026", start_date="2026-01-01", end_date="2026-12-31")
        # Valor do usuário: fica na finalização e depois de reabrir.
        BudgetInputValue.objects.create(budget=self.budget, code="M0798", group="MA", value=Decimal("120"))
        self.pricebook = Pricebook()
        for target, value in (
            ("input_values.structures.get_composition_source", self.pricebook),
            ("app.api.abc_views.get_composition_inputs", self.pricebook),
            ("app.api.views.get_calculate_budget", CalculateBudget(self.pricebook)),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def url(self, name="finalization"):
        return f"/budgets/{self.budget.pk}/{name}"

    def calculate(self):
        return self.client.post("/budgets/calculate", {
            "budget_id": str(self.budget.pk), "project_id": str(self.budget.project_id),
            "source_file_uf": "DF", "methodology": "SC", "type_system": "ON", "monetary_base_date": "2017-01-01",
            "services": [{"id": "1", "code": "S1", "description": "S", "unit": "dm³", "quantity": "2",
                          "compositions": [{"composition_id": "0307731", "reference_base_date": "2023-07-01",
                                            "factor": "1"}]}],
        }, format="json")

    def test_finaliza_copiando_o_sicro_usado_e_guarda_o_resultado(self):
        response = self.client.post(self.url())
        self.assertEqual(response.status_code, 201, response.content)
        summary = response.json()["finalization"]
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.status, Budget.Status.FINALIZED)
        # 120 + 50 + 2 × 10 = 190 por unidade; 2 unidades.
        self.assertEqual((summary["total_cost_before"], summary["total_cost"]), ("380.00", "380.00"))
        self.assertEqual((summary["structures_copied"], summary["input_values_copied"]), (2, 3))
        self.assertEqual(summary["missing_structures"], ["9999999"])
        self.assertEqual(summary["plans"], [self.plan.pk])
        copies = {
            (item.code, item.classification): item.value
            for item in self.budget.input_values.filter(source=BudgetInputValue.Source.FINALIZATION)
        }
        self.assertEqual(copies, {("M0786", ""): Decimal("10"), ("E9592", "PR"): Decimal("50"),
                                  ("E9592", "IM"): Decimal("20")})
        self.assertEqual(
            sorted(self.budget.composition_structures.values_list("code", "source")),
            [("0307731", "FINALIZATION"), ("5914655", "FINALIZATION")],
        )
        # Um nível da árvore por consulta: a raiz e depois os filhos.
        self.assertEqual([codes for codes, _ in self.pricebook.structure_calls],
                         [("0307731",), ("5914655", "9999999")])

    def test_mudar_o_pricebook_nao_muda_o_finalizado(self):
        self.client.post(self.url())
        self.pricebook.prices[("M0786", "")] = Decimal("999")
        self.pricebook.prices[("E9592", "PR")] = Decimal("999")

        stored = self.calculate().json()
        self.assertEqual(stored["budget"]["total_cost"], "380.00")
        self.assertIsNotNone(stored["finalization"])
        plan = self.client.get(f"/work-plans/{self.plan.pk}/calculation").json()
        self.assertIn("finalization", plan)
        # Recalcular com as cópias (cronograma, curva ABC) dá o mesmo.
        from app.api.abc_views import budget_calculation_request

        request = budget_calculation_request(Budget.objects.get(pk=self.budget.pk))
        self.assertEqual(self.pricebook.unit_cost(request.input_values), Decimal("190"))
        # As listas mostram só o que o usuário gravou.
        values = self.client.get(self.url("input-values")).json()
        self.assertEqual([item["code"] for item in values["results"]], ["M0798"])
        self.assertEqual(values["finalization_copies"], 3)
        self.assertEqual(self.client.get(self.url("composition-structures")).json()["finalization_copies"], 2)

    def test_reabrir_apaga_as_copias_e_mantem_o_do_usuario(self):
        self.client.post(self.url())
        self.pricebook.prices[("M0786", "")] = Decimal("15")
        response = self.client.delete(self.url())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["finalization"])
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.status, Budget.Status.ACTIVE)
        self.assertEqual(list(self.budget.input_values.values_list("code", flat=True)), ["M0798"])
        self.assertFalse(self.budget.composition_structures.exists())
        self.assertFalse(BudgetFinalization.objects.exists())
        # Ativo volta a usar o SICRO do dia: 120 + 50 + 2 × 15.
        self.assertEqual(self.calculate().json()["budget"]["total_cost"], "400.00")

    def test_estrutura_do_usuario_fica_e_os_filhos_dela_sao_copiados(self):
        structure = BudgetCompositionStructure.objects.create(
            budget=self.budget, code="0307731", reference_base_date="2023-07-01", production=Decimal("1"),
        )
        structure.items.create(position=1, input_group="AX", code="5914655", quantity=Decimal("1"))
        self.client.post(self.url())
        self.assertEqual(
            sorted(self.budget.composition_structures.values_list("code", "source")),
            [("0307731", "USER"), ("5914655", "FINALIZATION")],
        )
        self.client.delete(self.url())
        self.assertEqual(list(self.budget.composition_structures.values_list("code", flat=True)), ["0307731"])

    def test_so_ativo_finaliza_e_pricebook_fora_do_ar(self):
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.DRAFT)
        self.assertEqual(self.client.post(self.url()).status_code, 409)
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.ACTIVE)
        self.pricebook.error = "fora do ar"
        response = self.client.post(self.url())
        self.assertEqual(response.status_code, 502)
        # Nada ficou gravado.
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.status, Budget.Status.ACTIVE)
        self.assertEqual(self.budget.input_values.count(), 1)
        self.assertFalse(BudgetFinalization.objects.exists())
        self.assertEqual(self.client.delete(self.url()).status_code, 409)

    def test_detalhe_e_dados_de_calculo(self):
        self.client.post(self.url())
        detail = self.client.get(f"/budgets/{self.budget.pk}").json()
        self.assertEqual(detail["finalization"]["total_cost"], "380.00")
        data = self.client.get(self.url("calculation-data")).json()
        self.assertEqual(len(data["input_values"]), 4)
        self.assertIn({"code": "E9592", "value": "50.0000", "classification": "PR", "group": "EQ", "unit": "h"}, data["input_values"])
        self.assertEqual(sorted(item["generic_item"] for item in data["compositions_by_base_date"]["2023-07-01"]),
                         ["0307731", "5914655"])

    def test_revisor_so_le(self):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:7", "scope": ["budgets:budgets:read"], "superuser": True},
        )
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.post(self.url()).status_code, 403)
        self.assertEqual(self.client.delete(self.url()).status_code, 403)
