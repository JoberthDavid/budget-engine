from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, BudgetComposition, BudgetDomain, BudgetSchedule, BudgetService, Project
from app.ports.composition_calculator import ValuedComposition
from local_administration.models import LocalAdministrationComposition
from quotations.domain.sicro import PricebookError
from work_plans.models import WorkPlan, WorkPlanSchedule, WorkPlanService

D = Decimal
# Ausentes na tabela do DF de 01/2017.
MISSING_2017 = {"P9803", "P9958", "E9239", "E9131", "E9134", "E9129", "E9130"}


class FakeCatalog:
    error = None

    def available(self, codes, *, uf, data_base, type_system):
        if self.error:
            raise self.error
        return set(codes) - MISSING_2017


class FakeInputs:
    supports_batch = False

    def __init__(self):
        self.codes = []

    def value_inputs(self, *, composition_id, **_):
        self.codes.append(composition_id)
        inputs = tuple(
            SimpleNamespace(group=group, unit=unit, quantity=D(quantity), total_cost=D(0), code=code)
            for group, unit, quantity, code in (
                ("MO", "h", "2", "P9824"), ("EQ", "h", "9", "E9524"), ("MO", "mês", "0.01", "P9812")
            )
        )
        return SimpleNamespace(spec=ValuedComposition, inputs=inputs, unit_cost=D(0), fic_cost=D(0))


class LocalAdministrationAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        )
        BudgetSchedule.objects.create(budget=self.budget, start_month="2017-02-01", duration_months=12)
        BudgetDomain.objects.create(budget=self.budget, highway="BR-060", initial_km=D(0), final_km=D(150))
        self.service = BudgetService.objects.create(
            budget=self.budget, code="S1", description="CBUQ", unit="t", quantity=D(6100)
        )
        BudgetComposition.objects.create(
            budget=self.budget, service=self.service, composition_id="4011463", unit="t",
            reference_base_date="2017-01-01", factor=D(1),
        )
        self.catalog, self.inputs = FakeCatalog(), FakeInputs()
        for target, value in (
            ("local_administration.application.get_codes_catalog", self.catalog),
            ("app.api.abc_views.get_composition_inputs", self.inputs),
            ("app.api.abc_views.get_composition_inputs_cache", None),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.url = f"/budgets/{self.budget.pk}/local-administration"

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def put(self, expected=200, **body):
        response = self.client.put(self.url, body, format="json")
        self.assertEqual(response.status_code, expected, response.data)
        return response.data

    def create(self, expected=201):
        response = self.client.post(f"{self.url}/composition", format="json")
        self.assertEqual(response.status_code, expected, response.data)
        return response.data

    def lines(self, data):
        return {line["key"]: line for line in data["lines"]}

    def test_consulta_com_padroes_e_codigos_ausentes(self):
        data = self.client.get(self.url).data
        self.assertEqual((data["lane_km"], data["linked_coefficient"]), (D(300), D("1.5")))
        lines = self.lines(data)
        self.assertFalse(lines["fixed.E9239"]["priced"])
        options = {row["code"]: row["priced"] for row in lines["fixed.E9239"]["equivalents"]}
        self.assertEqual(options, {"E9134": False, "E9560": True})
        self.assertTrue(lines["linked.P9916"]["priced"])
        # Falta só a mão de obra, que a criação da composição estima.
        self.assertEqual(len(data["composition"]["missing"]), 1)
        self.assertTrue(data["composition"]["can_create"])
        self.assertFalse(self.put(workers_source="MANUAL")["composition"]["can_create"])

    def test_pricebook_fora_do_ar_nao_impede_a_tela(self):
        self.catalog.error = PricebookError("fora do ar")
        data = self.client.get(self.url).data
        self.assertEqual(data["price_error"], "fora do ar")
        self.assertIsNone(data["lines"][0]["priced"])

    def test_estima_a_mao_de_obra_pelas_horas(self):
        response = self.client.post(f"{self.url}/workforce", format="json")
        self.assertEqual(response.status_code, 200, response.data)
        # 6.100 × 2 h ÷ 182,49 e 6.100 × 0,01 mês, em 12 meses; equipamento não conta.
        expected = (D(12200) / D("182.49") + D(61)) / 12
        self.assertEqual(response.data["estimated_workers"], expected.quantize(D("0.0001")))

    def test_cria_atualiza_e_nao_conta_a_si_mesma(self):
        self.put(adjustments=[
            {"key": "fixed.E9239", "substitute_code": "E9560"}, {"key": "fixed.P9803", "substitute_code": "P9806"},
        ])
        data = self.create()
        record = LocalAdministrationComposition.objects.get(budget=self.budget)
        items = {item.code: item for item in record.main.composition_items.all()}
        self.assertEqual((record.main.fic, record.main.production, record.main.unit), (D("0.05"), D(1), "un"))
        # Auxiliar administrativo e o que substitui o almoxarife, 12 meses.
        self.assertEqual(items["P9806"].quantity, D(24))
        self.assertEqual(items["P9875"].quantity, D(36))
        self.assertNotIn("P9958", items)
        self.assertEqual((record.service.code, record.service.quantity), ("ADM", D(1)))
        self.assertEqual([m for m in data["composition"]["messages"] if "não tem preço" in m], [])
        self.assertFalse(data["composition"]["outdated"])
        estimate = data["estimated_workers"]

        self.assertTrue(self.put(manual_lane_km="500")["composition"]["outdated"])
        self.inputs.codes.clear()
        again = self.create(expected=200)
        self.assertNotIn(record.main.code, self.inputs.codes)
        self.assertEqual(again["estimated_workers"], estimate)
        self.assertFalse(again["composition"]["outdated"])
        self.assertEqual(self.budget.services.filter(code="ADM").count(), 1)
        self.assertEqual(LocalAdministrationComposition.objects.get().main_id, record.main_id)

    def test_avisa_codigo_sem_preco(self):
        self.put(workers_source="MANUAL", manual_workers="20")
        messages = self.create()["composition"]["messages"]
        warned = {m.split()[0] for m in messages if "não tem preço" in m}
        self.assertEqual(warned, {"P9803", "P9958", "E9239"})

    def test_valor_informado_supre_o_codigo_ausente(self):
        def inform(**body):
            response = self.client.post(
                f"/budgets/{self.budget.pk}/input-values", {"justification": "Cotação", **body}, format="json"
            )
            self.assertEqual(response.status_code, 201, response.data)
            return response.data

        self.assertEqual(inform(code="P9803", group="MO", value="3800")["unit"], "mês")
        self.assertEqual(inform(code="E9239", group="EQ", classification="PR", value="150")["unit"], "h")
        lines = self.lines(self.client.get(self.url).data)
        self.assertTrue(lines["fixed.P9803"]["priced"])
        self.assertFalse(lines["fixed.E9239"]["priced"])  # falta o custo improdutivo
        inform(code="E9239", group="EQ", classification="IM", value="30")
        self.assertTrue(self.lines(self.client.get(self.url).data)["fixed.E9239"]["priced"])

    def test_controle_tecnologico_pelo_servico(self):
        data = self.put(controls=[{"service_id": self.service.pk, "family": "34.16"}])
        self.assertEqual(data["laboratory_teams"], D(1))
        self.assertEqual(self.lines(data)["variable.P9833"]["total"], D(2))

    def test_validacoes(self):
        self.put(400, adjustments=[{"key": "fixed.P9842", "quantity": "2"}])
        self.put(400, adjustments=[{"key": "fixed.P9842", "substitute_code": "P9806"}])
        self.put(400, extras=[{"code": "P9827", "quantity": "2"}])
        self.put(400, controls=[{"service_id": 99999, "family": "34.16"}])
        self.put(400, manual_lane_km="0")
        self.put(extras=[{"code": "P9827", "quantity": "2", "justification": "Canteiro isolado"}])

    def test_falta_prazo_e_orcamento_finalizado(self):
        BudgetSchedule.objects.all().delete()
        self.assertIn("prazo", self.create(expected=400)["detail"])
        self.budget.status = Budget.Status.FINALIZED
        self.budget.save()
        self.put(409)
        self.create(expected=409)

    def test_escopo_de_leitura_nao_grava(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.put(403)
        self.assertEqual(self.client.post(f"{self.url}/workforce").status_code, 403)

    def test_entra_no_plano_de_trabalho(self):
        plan = WorkPlan.objects.create(
            budget=self.budget, name="Plano 1", start_date="2017-02-01", end_date="2018-01-31"
        )
        self.budget.quantity_source = Budget.QuantitySource.WORK_PLANS
        self.budget.save()
        WorkPlanSchedule.objects.create(plan=plan, start_month="2017-02-01", duration_months=24)
        self.put(workers_source="MANUAL", manual_workers="20")
        data = self.create()
        self.assertEqual(data["duration_months"], 24)
        record = LocalAdministrationComposition.objects.get()
        self.assertEqual(WorkPlanService.objects.get(service=record.service).direct_quantity, D(1))
        record.service.refresh_from_db()
        self.assertEqual(record.service.quantity, D(1))

    def test_troca_de_equipe_leva_a_composicao(self):
        self.put(workers_source="MANUAL", manual_workers="20")
        self.create()
        self.budget.project.team_id = 7
        self.budget.project.save()
        self.assertEqual(LocalAdministrationComposition.objects.get().main.team_id, 7)

    def test_aba_do_relatorio(self):
        from io import BytesIO

        from openpyxl import load_workbook

        from reports import xlsx
        from reports.collect import ReportData, _local_administration

        self.put(workers_source="MANUAL", manual_workers="20",
                 controls=[{"service_id": self.service.pk, "family": "34.16"}])
        data = ReportData(budget=self.budget, sections=["local_administration"])
        data.screens["local_administration"] = _local_administration(self.budget)
        content = xlsx.build(data)
        book = load_workbook(BytesIO(content) if isinstance(content, bytes) else content)
        texts = [str(cell) for row in book["Administração local"].iter_rows(values_only=True) for cell in row if cell]
        self.assertIn("Encarregado de conservação rodoviária", texts)
        self.assertIn("Concreto asfáltico e concreto asfáltico reciclado", texts)
