"""13, passo 1: valores de insumo do orçamento."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.adapters.composition_engine import CompositionEngineAdapter
from app.api.abc_views import budget_calculation_request
from app.application.abc_inputs import value_compositions
from app.application.calculate_budget import CalculateBudget
from app.domain.models import InputValueInput
from app.models import Budget, BudgetComposition, BudgetService
from input_values.models import BudgetInputValue
from quotations.test_api import QuotationAPITestBase


class InputValueApiTests(QuotationAPITestBase):
    def url(self):
        return f"/budgets/{self.budget.pk}/input-values"

    def add_quotation(self, **overrides):
        quotation = self.create(**overrides)
        self.assertEqual(quotation.status_code, 201, quotation.content)
        link = self.client.post(
            f"/budgets/{self.budget.pk}/quotations", {"quotation_id": quotation.json()["id"]}, format="json"
        )
        self.assertEqual(link.status_code, 201, link.content)
        return link.json()["id"]

    def adopt(self, link_id, **extra):
        return self.client.post(
            f"{self.url()}/from-quotation", {"budget_quotation_id": link_id, **extra}, format="json"
        )

    def test_material_informado_traz_descricao_unidade_e_valor_do_sicro(self):
        response = self.client.post(
            self.url(), {"code": "m0028", "group": "MA", "value": "95.5", "justification": "Mercado local"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(body["code"], "M0028")
        self.assertEqual((body["description"], body["unit"]), ("Areia média", "m³"))
        self.assertEqual((body["value"], body["sicro_value"]), ("95.5000", "80.0000"))
        self.assertEqual(body["difference_percent"], "19.38")
        self.assertEqual(body["source"], "MANUAL")
        listed = self.client.get(self.url()).json()
        self.assertEqual([item["code"] for item in listed["results"]], ["M0028"])

    def test_material_fora_do_sicro_responde_400(self):
        response = self.client.post(self.url(), {"code": "X999", "group": "MA", "value": "1"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("não encontrado no SICRO", response.json()["code"][0])

    def test_material_fora_do_sicro_vale_com_descricao_e_unidade(self):
        response = self.client.post(
            self.url(), {"code": "X999", "group": "MA", "value": "10", "description": "Contêiner", "unit": "un"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        item = self.budget.input_values.get()
        self.assertEqual((item.description, item.unit, item.sicro_value), ("Contêiner", "un", None))
        from own_items.pricing import budget_engine_values

        values = budget_engine_values(self.budget)
        sent = [value.engine_data() for value in values.values if value.code == "X999"]
        self.assertEqual((sent[0]["group"], sent[0]["unit"]), ("MA", "un"))

    def test_material_fora_do_sicro_usado_em_composicao_propria_traz_descricao_e_unidade(self):
        from own_items.models import OwnCompositionItem, OwnItem

        main = OwnItem.objects.create(kind="CO", code="PC-0001", description="Canteiro", unit="un", production=1)
        OwnCompositionItem.objects.create(
            composition=main, input_group="MA", code="M0071", description="Contêiner para guarita", unit="un",
            quantity=Decimal("0.1"),
        )
        response = self.client.post(self.url(), {"code": "M0071", "group": "MA", "value": "38431.51"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual((response.json()["description"], response.json()["unit"]), ("Contêiner para guarita", "un"))

    def test_equipamento_exige_produtivo_ou_improdutivo(self):
        response = self.client.post(self.url(), {"code": "E9001", "group": "EQ", "value": "10"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("classification", response.json())
        for classification, value in (("PR", "150"), ("IM", "40")):
            response = self.client.post(
                self.url(),
                {"code": "E9001", "group": "EQ", "classification": classification, "value": value,
                 "description": "Caminhão", "unit": "h"},
                format="json",
            )
            self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.budget.input_values.count(), 2)

    def test_mao_de_obra_nao_tem_classificacao(self):
        response = self.client.post(
            self.url(), {"code": "P9824", "group": "MO", "classification": "PR", "value": "10"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_repetido_responde_409_e_altera_pelo_patch(self):
        self.client.post(self.url(), {"code": "P9824", "group": "MO", "value": "10"}, format="json")
        response = self.client.post(self.url(), {"code": "P9824", "group": "MO", "value": "12"}, format="json")
        self.assertEqual(response.status_code, 409)
        item = self.budget.input_values.get()
        response = self.client.patch(f"/input-values/{item.pk}", {"value": "12"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["value"], "12.0000")
        self.assertEqual(self.client.delete(f"/input-values/{item.pk}").status_code, 204)
        self.assertFalse(self.budget.input_values.exists())

    def test_orcamento_finalizado_responde_409(self):
        item = BudgetInputValue.objects.create(budget=self.budget, code="P9824", group="MO", value=1)
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(
            self.client.post(self.url(), {"code": "P1", "group": "MO", "value": "1"}, format="json").status_code, 409
        )
        self.assertEqual(self.client.patch(f"/input-values/{item.pk}", {"value": "2"}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(f"/input-values/{item.pk}").status_code, 409)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_revisor_so_le(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        response = self.client.post(self.url(), {"code": "P1", "group": "MO", "value": "1"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_adotar_cotacao_usa_o_preco_reajustado_ate_a_data_base(self):
        # 88,00 em 05/2024, IGP-DI 1100 → data-base 07/2023, IGP-DI 1000: 80,00.
        link_id = self.add_quotation()
        response = self.adopt(link_id)
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual((body["code"], body["group"], body["classification"]), ("M0028", "MA", ""))
        self.assertEqual((body["value"], body["sicro_value"]), ("80.0000", "80.0000"))
        self.assertEqual(body["source"], "QUOTATION")
        self.assertEqual(body["budget_quotation_id"], link_id)
        self.assertEqual(body["justification"], "Cotação Areal Lemos de 10/05/2024: R$ 88,00/m³.")

    def test_adotar_de_novo_troca_o_valor(self):
        self.client.post(self.url(), {"code": "M0028", "group": "MA", "value": "50"}, format="json")
        link_id = self.add_quotation(unit_price="110.00")
        response = self.adopt(link_id, justification="Menor preço")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["value"], "100.0000")
        self.assertEqual(response.json()["justification"], "Menor preço")
        self.assertEqual(self.budget.input_values.count(), 1)
        # Digitar outro valor desfaz o vínculo com a cotação.
        item = self.budget.input_values.get()
        body = self.client.patch(f"/input-values/{item.pk}", {"value": "90"}, format="json").json()
        self.assertEqual((body["source"], body["budget_quotation_id"]), ("MANUAL", None))

    def test_adotar_cotacao_convertida_pelo_fator(self):
        # 88,00 por t, 1,5 t por m³: 132,00/m³ em 05/2024 → 120,00 na data-base.
        link_id = self.add_quotation(unit="t", unit_conversion_factor="1.5")
        response = self.adopt(link_id)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual((response.json()["value"], response.json()["unit"]), ("120.0000", "m³"))

    def test_unidade_diferente_sem_fator_responde_400(self):
        link_id = self.add_quotation(unit="t")
        response = self.adopt(link_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn("fator de conversão", response.json()["budget_quotation_id"][0])

    def test_cotacao_de_outro_orcamento_responde_400(self):
        response = self.adopt(999999)
        self.assertEqual(response.status_code, 400)

    def test_pricebook_fora_do_ar_responde_502(self):
        link_id = self.add_quotation()
        self.prices.error = "fora do ar"
        self.assertEqual(self.adopt(link_id).status_code, 502)


class FakeCalculator:
    def __init__(self):
        self.calls = []

    def calculate(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(unit_cost=Decimal("10"))


class InputValueCalculationTests(TestCase):
    def setUp(self):
        from app.models import Project

        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2023-07-01",
        )
        service = BudgetService.objects.create(
            budget=self.budget, label=1, code="S1", description="S", unit="m", quantity=Decimal("2"),
        )
        BudgetComposition.objects.create(
            budget=self.budget, service=service, label=1, composition_id="1107892",
            reference_base_date="2023-07-01", factor=Decimal("1"),
        )
        self.budget.refresh_from_db()

    def add_values(self):
        BudgetInputValue.objects.create(budget=self.budget, code="M0028", group="MA", value=Decimal("95.5"))
        BudgetInputValue.objects.create(
            budget=self.budget, code="E9001", group="EQ", classification="PR", value=Decimal("150")
        )

    def test_pedido_do_orcamento_leva_os_valores(self):
        self.add_values()
        request = budget_calculation_request(self.budget)
        self.assertEqual(
            sorted(request.input_values, key=lambda item: item.code),
            [
                InputValueInput("E9001", Decimal("150.0000"), "PR", group="EQ"),
                InputValueInput("M0028", Decimal("95.5000"), None, group="MA"),
            ],
        )

    def test_calculo_repassa_os_valores_so_quando_existem(self):
        calculator = FakeCalculator()
        CalculateBudget(calculator).execute(budget_calculation_request(self.budget))
        self.assertNotIn("input_values", calculator.calls[-1])
        self.add_values()
        CalculateBudget(calculator).execute(budget_calculation_request(self.budget))
        self.assertEqual(len(calculator.calls[-1]["input_values"]), 2)

    def test_calcular_orcamento_gravado_usa_os_valores(self):
        self.add_values()
        calculator = FakeCalculator()
        client = APIClient()
        client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": ["budgets:calculate"], "superuser": True},
        )
        body = {
            "budget_id": str(self.budget.pk), "project_id": str(self.budget.project_id), "source_file_uf": "DF",
            "methodology": "SC", "type_system": "ON", "monetary_base_date": "2023-07-01",
            "services": [{"id": "s1", "code": "S1", "description": "S", "unit": "m", "quantity": "2",
                          "compositions": [{"composition_id": "1107892", "reference_base_date": "2023-07-01",
                                            "factor": "1"}]}],
        }
        with patch("app.api.views.get_calculate_budget", return_value=CalculateBudget(calculator)):
            response = client.post("/budgets/calculate", body, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(calculator.calls[-1]["input_values"]), 2)

    def test_curva_abc_nao_usa_o_cache_com_valores(self):
        self.add_values()
        port = SimpleNamespace(calls=[])

        def value_inputs(**kwargs):
            port.calls.append(kwargs)
            return SimpleNamespace(composition_id="1107892")

        port.value_inputs = value_inputs
        cache = SimpleNamespace(get_many=lambda keys: self.fail("leu o cache"),
                                save_many=lambda valued: self.fail("gravou no cache"))
        valued, issues, stats = value_compositions(budget_calculation_request(self.budget), port, cache)
        self.assertEqual(issues, [])
        self.assertEqual(len(port.calls[0]["input_values"]), 2)
        self.assertEqual(stats.hits, 0)


class AdapterPayloadTests(TestCase):
    def setUp(self):
        self.session = SimpleNamespace(posts=[])

        def post(url, json=None, **_):
            self.session.posts.append(json)
            body = {"composition_id": "C1", "reference_base_date": "2023-07-01", "unit_cost": "1"}
            return SimpleNamespace(status_code=200, json=lambda: body)

        self.session.post = post
        self.adapter = CompositionEngineAdapter(base_url="http://gw", token="t", session=self.session)
        self.context = dict(
            source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2023-07-01",
            composition_id="C1", reference_base_date="2023-07-01",
        )

    def test_sem_valores_o_pedido_nao_muda(self):
        self.adapter.calculate(**self.context, overrides={})
        self.assertNotIn("input_values", self.session.posts[-1])

    def test_valores_vao_no_corpo(self):
        self.adapter.calculate(
            **self.context, overrides={},
            input_values=(InputValueInput("M0028", Decimal("95.5000")), InputValueInput("E1", Decimal("2"), "IM")),
        )
        self.assertEqual(
            self.session.posts[-1]["input_values"],
            [{"code": "M0028", "value": "95.5000", "classification": None},
             {"code": "E1", "value": "2", "classification": "IM"}],
        )
