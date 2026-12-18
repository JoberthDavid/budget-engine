"""Cotações: insumos novos que substituem itens do SICRO no orçamento."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.api.abc_views import budget_calculation_request
from app.models import Budget, BudgetComposition, BudgetService, Project
from input_values.models import BudgetCompositionStructure, BudgetInputSubstitution, BudgetInputValue
from input_values.tests.test_structures import FakeSource

MATERIAL = SimpleNamespace(description="Cimento", unit="kg", unit_price=Decimal("0.80"))


class SubstitutionApiTests(TestCase):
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
        self.material = (MATERIAL, None)
        patcher = patch("input_values.api.substitution_views._sicro_material", side_effect=lambda *_: self.material)
        patcher.start()
        self.addCleanup(patcher.stop)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:7", "scope": list(scopes), "superuser": True},
        )

    def url(self):
        return f"/budgets/{self.budget.pk}/input-substitutions"

    def create(self, **data):
        return self.client.post(self.url(), data, format="json")

    def test_material_traz_descricao_e_unidade_do_sicro_e_gera_o_codigo(self):
        response = self.create(group="MA", sicro_code="m0028", description="Cimento CP-II local", value="0.65",
                               supplier="Loja A", quoted_at="2024-03-01")
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(
            (body["sicro_code"], body["sicro_description"], body["sicro_unit"], body["code"], body["value"]),
            ("M0028", "Cimento", "kg", "CT-MA-001", "0.6500"),
        )
        self.assertEqual(body["updated_by_user_id"], 7)
        second = self.create(group="MA", sicro_code="M0029", description="Areia", value="1")
        self.assertEqual(second.json()["code"], "CT-MA-002")
        self.assertEqual(self.create(group="MA", sicro_code="M0028", description="X", value="1").status_code, 409)
        listed = self.client.get(self.url(), {"group": "MA"}).json()["results"]
        self.assertEqual([row["code"] for row in listed], ["CT-MA-001", "CT-MA-002"])
        self.assertEqual(self.client.get(self.url(), {"group": "EQ"}).json()["results"], [])

    def test_material_fora_do_sicro_e_codigo_repetido(self):
        self.material = (None, None)
        self.assertEqual(self.create(group="MA", sicro_code="M9999", description="X", value="1").status_code, 400)
        self.material = (MATERIAL, None)
        self.assertEqual(
            self.create(group="MA", sicro_code="M0028", code="cot-1", description="X", value="1").json()["code"],
            "COT-1",
        )
        response = self.create(group="MA", sicro_code="M0029", code="COT-1", description="Y", value="1")
        self.assertEqual(response.status_code, 400)
        self.assertIn("code", response.json())

    def test_equipamento_exige_os_dois_valores_e_mao_de_obra_o_valor(self):
        response = self.create(group="EQ", sicro_code="E9592", description="Caminhão locado", productive_value="200")
        self.assertEqual(response.status_code, 400)
        response = self.create(
            group="EQ", sicro_code="E9592", sicro_description="Caminhão", sicro_unit="h",
            description="Caminhão locado", productive_value="200", unproductive_value="80",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["code"], "CT-EQ-001")
        self.assertEqual(self.create(group="MO", sicro_code="P9821", description="Pedreiro").status_code, 400)
        self.assertEqual(
            self.create(group="MO", sicro_code="P9821", description="Pedreiro", value="30").status_code, 201
        )

    def test_auxiliar_vem_do_sicro_na_data_base_das_composicoes(self):
        response = self.create(group="AX", sicro_code="0307731", description="Apoio fornecido", value="150")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.source.calls, [("0307731", "2023-07-01")])
        body = response.json()
        self.assertEqual((body["sicro_description"], body["sicro_unit"], body["code"]),
                         ("Aparelho de apoio", "dm³", "CT-AX-001"))
        self.assertEqual(self.create(group="AX", sicro_code="9999999", description="X", value="1").status_code, 400)
        self.source.error = "fora do ar"
        self.assertEqual(self.create(group="AX", sicro_code="0307732", description="X", value="1").status_code, 502)

    def test_conflitos_com_valores_de_insumo_e_estruturas(self):
        BudgetInputValue.objects.create(budget=self.budget, code="M0028", group="MA", value=Decimal("1"))
        self.assertEqual(self.create(group="MA", sicro_code="M0028", description="X", value="1").status_code, 409)
        structure = self.client.post(
            f"/budgets/{self.budget.pk}/composition-structures",
            {"code": "0307731", "reference_base_date": "2023-07-01"}, format="json",
        )
        self.assertEqual(structure.status_code, 201, structure.content)
        self.assertEqual(self.create(group="AX", sicro_code="0307731", description="X", value="1").status_code, 409)
        self.client.delete(f"/composition-structures/{structure.json()['id']}")
        self.assertEqual(self.create(group="AX", sicro_code="0307731", description="X", value="1").status_code, 201)
        # E o contrário: a cotação bloqueia valor de insumo e estrutura.
        again = self.client.post(
            f"/budgets/{self.budget.pk}/composition-structures",
            {"code": "0307731", "reference_base_date": "2023-07-01"}, format="json",
        )
        self.assertEqual(again.status_code, 409)
        self.assertEqual(self.create(group="MO", sicro_code="P9821", description="P", value="3").status_code, 201)
        response = self.client.post(
            f"/budgets/{self.budget.pk}/input-values",
            {"code": "P9821", "group": "MO", "value": "5", "description": "P", "unit": "h"}, format="json",
        )
        self.assertEqual(response.status_code, 409, response.content)

    def test_patch_delete_finalizado_e_revisor(self):
        row = self.create(group="MO", sicro_code="P9821", description="Pedreiro", value="30").json()
        response = self.client.patch(f"/input-substitutions/{row['id']}", {"value": "35", "code": "mo-1"},
                                     format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["value"], response.json()["code"]), ("35.0000", "MO-1"))
        response = self.client.patch(f"/input-substitutions/{row['id']}", {"code": "P9821"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.delete(f"/input-substitutions/{row['id']}").status_code, 403)
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.client.delete(f"/input-substitutions/{row['id']}").status_code, 409)
        self.assertEqual(self.create(group="MO", sicro_code="P9822", description="S", value="1").status_code, 409)
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.DRAFT)
        self.assertEqual(self.client.delete(f"/input-substitutions/{row['id']}").status_code, 204)
        self.assertFalse(BudgetInputSubstitution.objects.exists())


class SubstitutionCalculationTests(TestCase):
    def setUp(self):
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        )

        self.budget.refresh_from_db()

    def add(self, **data):
        return BudgetInputSubstitution.objects.create(budget=self.budget, **data)

    def test_equipamento_material_e_mao_de_obra_viram_valores_com_o_substituto(self):
        # O valor de insumo do mesmo código (ex.: cópia da finalização) sai.
        BudgetInputValue.objects.create(
            budget=self.budget, code="M0028", group="MA", value=Decimal("9"),
            source=BudgetInputValue.Source.FINALIZATION,
        )
        BudgetInputValue.objects.create(budget=self.budget, code="M0786", group="MA", value=Decimal("4"))
        self.add(group="MA", sicro_code="M0028", code="CT-MA-001", description="Cimento local", value=Decimal("0.65"))
        self.add(group="EQ", sicro_code="E9592", code="CT-EQ-001", description="Caminhão locado",
                 productive_value=Decimal("200"), unproductive_value=Decimal("80"))
        values = {
            (item.code, item.classification): item.engine_data()
            for item in budget_calculation_request(self.budget).input_values
        }
        self.assertEqual(
            values[("M0028", None)],
            {"code": "M0028", "value": "0.6500", "classification": None,
             "substitute_code": "CT-MA-001", "substitute_description": "Cimento local"},
        )
        self.assertEqual(values[("E9592", "PR")]["value"], "200.0000")
        self.assertEqual(values[("E9592", "IM")]["substitute_code"], "CT-EQ-001")
        self.assertEqual(values[("M0786", None)]["value"], "4.0000")
        self.assertEqual(len(values), 4)

    def test_auxiliar_vira_estrutura_de_preco_fechado_em_qualquer_data_base(self):
        structure = BudgetCompositionStructure.objects.create(
            budget=self.budget, code="0307731", reference_base_date="2023-07-01", description="Apoio", unit="dm³", production=Decimal("1"),
            source=BudgetCompositionStructure.Source.FINALIZATION,
        )
        self.assertTrue(structure.pk)
        self.budget.refresh_from_db()
        self.add(group="AX", sicro_code="0307731", sicro_unit="dm³", code="CT-AX-001", description="Apoio fornecido",
                 value=Decimal("150"))
        request = budget_calculation_request(self.budget)
        self.assertEqual([(s.code, s.reference_base_date) for s in request.composition_structures], [("0307731", "*")])
        payload = request.composition_structures[0].payload
        self.assertEqual((payload["production"], payload["fic"]), ("1", "0"))
        self.assertEqual(
            [(m["generic_item"], m["input_quantity"], m["unit"]) for m in payload["materials"]],
            [("CT-AX-001", "1", "dm³")],
        )
        self.assertEqual(
            [item.engine_data() for item in request.input_values],
            [{"code": "CT-AX-001", "value": "150.0000", "classification": None, "own": True, "group": "MA",
              "unit": "dm³"}],
        )
