from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from annual_plans.models import AnnualWorkPlan
from app.domain.models import CalculatedBudget, CompositionResult, ServiceItemResult
from app.models import Budget, BudgetComposition, BudgetService, BudgetServiceGroup, Project


class FakeCalculate:
    """Custo unitário fixo por composição: 467,22 e 502,76 (com BDI ×1,25)."""

    COSTS = {"1107892": Decimal("467.22"), "1604363": Decimal("502.76"), "9999100": Decimal("80932.55")}

    def execute(self, request):
        services = tuple(
            ServiceItemResult(
                id=service.id, code=service.code, description="", unit="", quantity=service.quantity,
                unit_cost=Decimal("0"), total_cost=Decimal("0"),
                compositions=tuple(
                    CompositionResult(
                        composition_id=item.composition_id, reference_base_date=item.reference_base_date,
                        factor=item.factor, unit_cost=self.COSTS[item.composition_id], total_cost=Decimal("0"),
                        unit_price=(self.COSTS[item.composition_id] * Decimal("1.25")).quantize(Decimal("0.01")),
                    )
                    for item in service.compositions
                ),
            )
            for service in request.services
        )
        budget = CalculatedBudget(
            id=request.budget_id, project_id=request.project_id, source_file_uf="DF", methodology="SC",
            type_system="ON", monetary_base_date="2017-01-01", total_cost=Decimal("0"), services=services,
        )
        return "calc", budget, []


class AnnualPlanAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        )
        self.group = BudgetServiceGroup.objects.create(budget=self.budget, code="01", description="Conservação", position=1)
        self.corrective = BudgetService.objects.create(
            budget=self.budget, group=self.group, label=1, code="01.01", description="Corretiva",
            unit="km", quantity=Decimal("1"),
        )
        self.monthly = BudgetService.objects.create(
            budget=self.budget, label=2, code="02.01", description="Mensal", unit="mês", quantity=Decimal("1"),
        )
        for label, (code, factor) in enumerate((("1107892", "0.1"), ("1604363", "0.2")), start=1):
            BudgetComposition.objects.create(
                budget=self.budget, service=self.corrective, label=label, composition_id=code,
                reference_base_date="2023-07-01", factor=Decimal(factor),
            )
        BudgetComposition.objects.create(
            budget=self.budget, service=self.monthly, label=1, composition_id="9999100",
            reference_base_date="2023-07-01", factor=Decimal("1"),
        )
        self.ner = patch("annual_plans.application.budget_ner", return_value=None)
        self.ner_mock = self.ner.start()
        self.addCleanup(self.ner.stop)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def create_plan(self, year, **extra):
        response = self.client.post(f"/budgets/{self.budget.pk}/annual-plans", {"year": year, **extra}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        return AnnualWorkPlan.objects.get(budget=self.budget, year=year)

    def put_services(self, plan, services):
        return self.client.put(f"/annual-plans/{plan.pk}/services", {"services": services}, format="json")

    def measure_2026(self, plan):
        response = self.put_services(plan, [
            {"service_id": self.corrective.pk, "inventory_quantity": "294.4", "inventory_unit": "km",
             "effort_level": "0.01", "effort_unit": "m/m"},
            {"service_id": self.monthly.pk, "quantity_mode": "DIRECT", "direct_quantity": "12"},
        ])
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_estrutura_e_plano_vazio(self):
        response = self.client.get(f"/budgets/{self.budget.pk}/annual-plan")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["groups"], [{"id": self.group.pk, "code": "01", "description": "Conservação", "position": 1}])
        # Serviços com grupo primeiro, pela ordem do grupo; sem grupo no fim.
        self.assertEqual([s["code"] for s in response.data["services"]], ["01.01", "02.01"])
        self.assertEqual(response.data["plans"], [])
        codes = {s["code"]: s for s in response.data["services"]}
        self.assertEqual(codes["01.01"]["group_id"], self.group.pk)
        self.assertEqual([c["factor"] for c in codes["01.01"]["compositions"]], ["0.100000", "0.200000"])

    def test_medicoes_e_quantidades(self):
        plan = self.create_plan(2026)
        data = self.measure_2026(plan)

        (row,) = data["plans"]
        self.assertEqual((row["start_date"], row["end_date"]), ("2026-01-01", "2026-12-31"))
        services = {s["service_id"]: s for s in row["services"]}
        corrective = services[self.corrective.pk]
        self.assertEqual(corrective["work_quantity"], "2.9440")
        self.assertEqual([c["quantity"] for c in corrective["compositions"]], ["0.2944", "0.5888"])
        self.assertEqual(services[self.monthly.pk]["work_quantity"], "12.0000")

        # Só os serviços enviados mudam; remove tira a medição.
        response = self.put_services(plan, [{"service_id": self.monthly.pk, "remove": True}])
        self.assertEqual([s["service_id"] for s in response.data["plans"][0]["services"]], [self.corrective.pk])

    def test_esforco_pelo_ner_do_orcamento(self):
        plan = self.create_plan(2026)
        self.ner_mock.return_value = 3
        response = self.put_services(plan, [
            {"service_id": self.corrective.pk, "inventory_quantity": "100", "effort_source": "NER"},
        ])
        service = response.data["plans"][0]["services"][0]
        self.assertEqual((service["effort_level"], service["work_quantity"]), ("3", "300.0000"))
        self.assertEqual(response.data["issues"], [])

        self.ner_mock.return_value = None
        response = self.client.get(f"/budgets/{self.budget.pk}/annual-plan")
        self.assertEqual(response.data["plans"][0]["services"][0]["work_quantity"], "0.0000")
        self.assertEqual(response.data["issues"][0]["code"], "PLAN_NER_MISSING")

    def test_repeticao_le_o_plano_de_origem_e_vira_independente_com_copia(self):
        base = self.create_plan(2026)
        self.measure_2026(base)
        repeat = self.create_plan(2027, mode="REPEAT", source_plan_id=base.pk)

        data = self.client.get(f"/budgets/{self.budget.pk}/annual-plan").data
        repeated = data["plans"][1]
        self.assertEqual((repeated["mode"], repeated["source_year"]), ("REPEAT", 2026))
        self.assertTrue(all(s["inherited"] for s in repeated["services"]))
        self.assertEqual(len(repeated["services"]), 2)
        # Repetição não edita.
        self.assertEqual(self.put_services(repeat, [{"service_id": self.monthly.pk, "remove": True}]).status_code, 409)

        response = self.client.patch(f"/annual-plans/{repeat.pk}", {"mode": "INDEPENDENT"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        independent = response.data["plans"][1]
        self.assertFalse(any(s["inherited"] for s in independent["services"]))
        self.assertEqual(repeat.service_plans.count(), 2)

    def test_excluir_plano_repetido_copia_para_quem_repetia(self):
        base = self.create_plan(2026)
        self.measure_2026(base)
        repeat = self.create_plan(2027, mode="REPEAT", source_plan_id=base.pk)

        response = self.client.delete(f"/annual-plans/{base.pk}")

        self.assertEqual(response.status_code, 200)
        (row,) = response.data["plans"]
        self.assertEqual((row["year"], row["mode"]), (2027, "INDEPENDENT"))
        self.assertEqual(repeat.service_plans.count(), 2)

    def test_validacoes_do_plano(self):
        plan = self.create_plan(2026)
        url = f"/budgets/{self.budget.pk}/annual-plans"
        for payload, field in (
            ({"year": 2026}, "year"),
            ({}, "year"),
            ({"year": 2027, "mode": "REPEAT"}, "source_plan_id"),
            ({"year": 2027, "start_date": "2027-05-01", "end_date": "2027-01-01"}, "end_date"),
        ):
            response = self.client.post(url, payload, format="json")
            self.assertEqual(response.status_code, 400, payload)
            self.assertIn(field, response.data.get("details", response.data))
        response = self.client.patch(f"/annual-plans/{plan.pk}", {"mode": "REPEAT", "source_plan_id": plan.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        other = BudgetService.objects.create(
            budget=Budget.objects.create(project=self.budget.project, source_file_uf="DF", methodology="SC",
                                         type_system="ON", monetary_base_date="2017-01-01"),
            code="X", description="X", unit="m", quantity=1,
        )
        self.assertEqual(self.put_services(plan, [{"service_id": other.pk}]).status_code, 400)

    def test_aplica_as_quantidades_no_orcamento(self):
        plan = self.create_plan(2026)
        self.measure_2026(plan)
        self.put_services(plan, [{"service_id": self.monthly.pk, "quantity_mode": "DIRECT", "direct_quantity": "0"}])

        response = self.client.post(f"/annual-plans/{plan.pk}/apply", {}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.corrective.refresh_from_db()
        self.monthly.refresh_from_db()
        self.assertEqual(self.corrective.quantity, Decimal("2.944"))
        # Quantidade zero não vai ao orçamento (o cálculo recusa serviço zerado).
        self.assertEqual(self.monthly.quantity, Decimal("1"))
        self.assertEqual(response.data["applied"]["skipped"][0]["reason"], "ZERO_QUANTITY")
        self.assertIsNotNone(response.data["plans"][0]["applied_at"])

    @patch("annual_plans.api.views.get_calculate_budget", return_value=FakeCalculate())
    def test_relatorio(self, _):
        plan = self.create_plan(2026)
        self.measure_2026(plan)
        self.create_plan(2027, mode="REPEAT", source_plan_id=plan.pk)

        response = self.client.get(f"/budgets/{self.budget.pk}/annual-plan/report")

        self.assertEqual(response.status_code, 200, response.data)
        first = response.data["plans"][0]
        group = first["groups"][0]
        self.assertEqual((group["code"], group["description"]), ("01", "Conservação"))
        (service,) = group["services"]
        # 0,2944 × 467,22 + 0,5888 × 502,76 = 137,55 + 296,03 (como na demonstração).
        self.assertEqual([c["total_cost"] for c in service["compositions"]], ["137.55", "296.03"])
        self.assertEqual(service["total_cost"], "433.58")
        self.assertEqual(first["groups"][1]["description"], "Sem grupo")
        # 12 × 80.932,55 = 971.190,60.
        self.assertEqual(first["groups"][1]["total_cost"], "971190.60")
        self.assertEqual(first["total_cost"], "971624.18")
        self.assertEqual(response.data["plans"][1]["total_cost"], "971624.18")
        self.assertEqual(response.data["total_cost"], "1943248.36")

    def test_orcamento_finalizado_e_escopos(self):
        plan = self.create_plan(2026)
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.client.post(f"/annual-plans/{plan.pk}/apply").status_code, 409)
        self.assertEqual(self.put_services(plan, []).status_code, 409)
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(f"/budgets/{self.budget.pk}/annual-plan").status_code, 200)
        self.assertEqual(self.client.delete(f"/annual-plans/{plan.pk}").status_code, 403)


class ServiceGroupAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": ["budgets:budgets:read", "budgets:budgets:update"], "superuser": True},
        )
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2017-01-01",
        )

    def test_cria_grupo_liga_servico_e_aparece_no_orcamento(self):
        response = self.client.post(
            f"/budgets/{self.budget.pk}/service-groups", {"code": "01", "description": "Conservação"}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        group_id = response.data["id"]
        repeated = self.client.post(
            f"/budgets/{self.budget.pk}/service-groups", {"code": "01", "description": "Outro"}, format="json"
        )
        self.assertEqual(repeated.status_code, 400)

        service = self.client.post(
            f"/budgets/{self.budget.pk}/services",
            {"code": "01.01", "description": "Corretiva", "unit": "km", "quantity": "1", "group_id": group_id},
            format="json",
        )
        self.assertEqual(service.status_code, 201, service.data)
        self.assertEqual(service.data["group_id"], group_id)

        detail = self.client.get(f"/budgets/{self.budget.pk}").data
        self.assertEqual(detail["service_groups"][0]["code"], "01")
        self.assertEqual(detail["services"][0]["group_id"], group_id)

        patched = self.client.patch(f"/service-groups/{group_id}", {"description": "Conservação rotineira"}, format="json")
        self.assertEqual(patched.data["description"], "Conservação rotineira")

        self.assertEqual(self.client.delete(f"/service-groups/{group_id}").status_code, 204)
        self.assertIsNone(BudgetService.objects.get().group_id)

    def test_grupo_de_outro_orcamento_e_recusado(self):
        other = Budget.objects.create(
            project=self.budget.project, source_file_uf="DF", methodology="SC", type_system="ON",
            monetary_base_date="2017-01-01",
        )
        group = BudgetServiceGroup.objects.create(budget=other, code="01", description="X")
        response = self.client.post(
            f"/budgets/{self.budget.pk}/services",
            {"code": "S", "description": "S", "unit": "m", "quantity": "1", "group_id": group.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("group_id", response.data.get("details", response.data))
