from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.application.calculate_budget import CalculateBudget
from app.models import Budget, BudgetComposition, BudgetService, BudgetServiceGroup, Project
from work_plans.models import WorkPlan, WorkPlanService


class FakeCompositions:
    """Custo unitário fixo por composição."""

    COSTS = {"1107892": Decimal("100.00"), "1604363": Decimal("50.00"), "9999100": Decimal("1000.00")}

    def calculate(self, **kwargs):
        return SimpleNamespace(unit_cost=self.COSTS[kwargs["composition_id"]])


def fake_calculate():
    return CalculateBudget(FakeCompositions())


class WorkPlanTestCase(TestCase):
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
        self.group = BudgetServiceGroup.objects.create(budget=self.budget, code="01", description="Conservação", position=1)
        self.mowing = BudgetService.objects.create(
            budget=self.budget, group=self.group, label=1, code="01.01", description="Roçada",
            unit="m²", quantity=Decimal("1"),
        )
        self.monthly = BudgetService.objects.create(
            budget=self.budget, label=2, code="02.01", description="Mensal", unit="mês", quantity=Decimal("1"),
        )
        self.idle = BudgetService.objects.create(
            budget=self.budget, label=3, code="03.01", description="Sem plano", unit="un", quantity=Decimal("5"),
        )
        for label, (code, factor) in enumerate((("1107892", "1"), ("1604363", "0.5")), start=1):
            BudgetComposition.objects.create(
                budget=self.budget, service=self.mowing, label=label, composition_id=code,
                reference_base_date="2023-07-01", factor=Decimal(factor),
            )
        for service in (self.monthly, self.idle):
            BudgetComposition.objects.create(
                budget=self.budget, service=service, label=1, composition_id="9999100",
                reference_base_date="2023-07-01", factor=Decimal("1"),
            )
        for target in ("work_plans.api.views.get_calculate_budget", "work_plans.schedule.get_calculate_budget"):
            patcher = patch(target, side_effect=fake_calculate)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ner = patch("work_plans.application.budget_ner", return_value=4)
        self.ner.start()
        self.addCleanup(self.ner.stop)

    def create_plan(self, name, start="2026-01-01", end="2026-12-31", **extra):
        response = self.client.post(
            f"/budgets/{self.budget.pk}/work-plans",
            {"name": name, "start_date": start, "end_date": end, **extra},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        return WorkPlan.objects.get(budget=self.budget, name=name)

    def measure(self, plan, services):
        response = self.client.put(f"/work-plans/{plan.pk}/services", {"services": services}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def measure_default(self, plan):
        return self.measure(plan, [
            {"service_id": self.mowing.pk, "inventory_quantity": "100", "inventory_unit": "km",
             "effort_source": "NER", "effort_unit": "roçadas/ano"},
            {"service_id": self.monthly.pk, "quantity_mode": "DIRECT", "direct_quantity": "12"},
        ])

    def use_work_plans(self):
        response = self.client.patch(f"/budgets/{self.budget.pk}", {"quantity_source": "WORK_PLANS"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)

    def quantities(self):
        return {s.code: s.quantity for s in BudgetService.objects.filter(budget=self.budget)}


class WorkPlanAPITests(WorkPlanTestCase):
    def test_estrutura_e_lista_de_planos(self):
        self.create_plan("2026")
        data = self.client.get(f"/budgets/{self.budget.pk}/work-plans").data
        self.assertEqual(data["quantity_source"], "MANUAL")
        self.assertEqual(data["ner"], 4)
        self.assertEqual(data["groups"][0]["code"], "01")
        self.assertEqual([s["code"] for s in data["services"]], ["01.01", "02.01", "03.01"])
        self.assertEqual(data["plans"][0]["name"], "2026")
        self.assertEqual(data["plans"][0]["measured_services"], 0)

    def test_medicoes_quantidades_e_composicoes(self):
        plan = self.create_plan("2026")
        data = self.measure_default(plan)
        rows = {row["service_id"]: row for row in data["plan"]["measurements"]}
        # 100 km × NER 4 = 400; composições: 400 × 1 e 400 × 0,5.
        self.assertEqual(rows[self.mowing.pk]["quantity"], "400.0000")
        self.assertEqual(rows[self.mowing.pk]["effort_level"], "4")
        self.assertEqual([c["quantity"] for c in rows[self.mowing.pk]["compositions"]], ["400.0000", "200.0000"])
        self.assertEqual(rows[self.monthly.pk]["quantity"], "12.0000")
        self.assertNotIn(self.idle.pk, rows)
        self.assertEqual(WorkPlanService.objects.get(plan=plan, service=self.mowing).quantity, Decimal("400"))
        # Orçamento ainda manual: as quantidades dele não mudam.
        self.assertEqual(self.quantities()["01.01"], Decimal("1"))

        removed = self.measure(plan, [{"service_id": self.monthly.pk, "remove": True}])
        self.assertEqual([r["service_id"] for r in removed["plan"]["measurements"]], [self.mowing.pk])

    def test_orcamento_soma_os_planos_e_repeticao_conta_de_novo(self):
        first = self.create_plan("2026")
        self.measure_default(first)
        self.create_plan("2027", start="2027-01-01", end="2027-12-31", mode="REPEAT", source_plan_id=first.pk)

        self.use_work_plans()
        self.assertEqual(
            self.quantities(), {"01.01": Decimal("800"), "02.01": Decimal("24"), "03.01": Decimal("0")}
        )
        # Com a soma, a quantidade não se digita no orçamento.
        refused = self.client.patch(f"/services/{self.mowing.pk}", {"quantity": "3"}, format="json")
        self.assertEqual(refused.status_code, 400)
        ok = self.client.patch(f"/services/{self.mowing.pk}", {"description": "Roçada manual"}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)

        # Mudar a medição muda a soma na hora.
        data = self.measure(first, [{"service_id": self.monthly.pk, "quantity_mode": "DIRECT", "direct_quantity": "6"}])
        self.assertEqual(data["budget_quantities_changed"], [self.monthly.pk])
        self.assertEqual(self.quantities()["02.01"], Decimal("12"))

        # Excluir a origem: o plano que a repetia fica com cópia das medições.
        self.client.delete(f"/work-plans/{first.pk}")
        follower = WorkPlan.objects.get(name="2027")
        self.assertEqual(follower.mode, "INDEPENDENT")
        self.assertEqual(follower.services.count(), 2)
        self.assertEqual(self.quantities()["01.01"], Decimal("400"))

    def test_plano_em_repeticao_nao_edita_e_nao_repete_a_si_mesmo(self):
        first = self.create_plan("2026")
        second = self.create_plan("2027", mode="REPEAT", source_plan_id=first.pk)
        response = self.client.put(f"/work-plans/{second.pk}/services", {"services": []}, format="json")
        self.assertEqual(response.status_code, 409)
        loop = self.client.patch(f"/work-plans/{first.pk}", {"mode": "REPEAT", "source_plan_id": second.pk}, format="json")
        self.assertEqual(loop.status_code, 400)
        repeated = self.client.post(
            f"/budgets/{self.budget.pk}/work-plans",
            {"name": "2026", "start_date": "2026-01-01", "end_date": "2026-12-31"},
            format="json",
        )
        self.assertEqual(repeated.status_code, 400)

    def test_justificativa_por_composicao(self):
        plan = self.create_plan("2026")
        composition = self.mowing.compositions.order_by("id").first()
        other = self.budget.compositions.exclude(service=self.mowing).first()
        base = {"service_id": self.mowing.pk, "quantity_mode": "DIRECT", "direct_quantity": "10"}
        data = self.measure(
            plan, [{**base, "justification": "Serviço", "composition_justifications": {str(composition.pk): " Mais uma "}}]
        )
        item = next(m for m in data["plan"]["measurements"] if m["service_id"] == self.mowing.pk)
        self.assertEqual(item["justification"], "Serviço")
        self.assertEqual(item["composition_justifications"], {str(composition.pk): "Mais uma"})
        # Texto vazio retira; composição de outro serviço é recusada.
        data = self.measure(plan, [{**base, "composition_justifications": {str(composition.pk): ""}}])
        item = next(m for m in data["plan"]["measurements"] if m["service_id"] == self.mowing.pk)
        self.assertEqual(item["composition_justifications"], {})
        if other is not None:
            refused = self.client.put(
                f"/work-plans/{plan.pk}/services",
                {"services": [{**base, "composition_justifications": {str(other.pk): "x"}}]},
                format="json",
            )
            self.assertEqual(refused.status_code, 400)

    def test_estrutura_traz_a_unidade_da_composicao(self):
        plan = self.create_plan("2026")
        composition = self.budget.compositions.order_by("id").first()
        composition.unit = "m³"
        composition.save(update_fields=["unit"])
        data = self.client.get(f"/work-plans/{plan.pk}").data
        units = {
            item["id"]: item["unit"]
            for service in data["services"]
            for item in service["compositions"]
        }
        self.assertEqual(units[composition.pk], "m³")

    def test_fit_da_composicao_e_compartilhado_por_todos_os_planos(self):
        self.use_work_plans()
        first = self.create_plan("2026")
        second = self.create_plan("2027", start="2027-01-01", end="2027-12-31")
        compositions = list(self.budget.compositions.order_by("id"))
        selected = compositions[0]
        enabled = self.client.patch(
            f"/budget-compositions/{selected.pk}", {"fit_applies": True}, format="json"
        )
        self.assertEqual(enabled.status_code, 200, enabled.data)

        for plan in (first, second):
            data = self.client.get(f"/work-plans/{plan.pk}").data
            flags = {
                composition["id"]: composition["fit_applies"]
                for service in data["services"]
                for composition in service["compositions"]
            }
            self.assertTrue(flags[selected.pk])
            self.assertFalse(flags[compositions[1].pk])

        disabled = self.client.patch(
            f"/budget-compositions/{selected.pk}", {"fit_applies": False}, format="json"
        )
        self.assertEqual(disabled.status_code, 200, disabled.data)
        for plan in (first, second):
            data = self.client.get(f"/work-plans/{plan.pk}").data
            flags = {
                composition["id"]: composition["fit_applies"]
                for service in data["services"]
                for composition in service["compositions"]
            }
            self.assertFalse(flags[selected.pk])

    def test_calculo_do_plano_deixa_de_fora_o_que_ele_nao_mede(self):
        plan = self.create_plan("2026")
        self.measure_default(plan)
        data = self.client.get(f"/work-plans/{plan.pk}/calculation").data
        services = {s["code"]: s for s in data["budget"]["services"]}
        self.assertEqual(set(services), {"01.01", "02.01"})
        # 400 × 100 × 1 + 400 × 50 × 0,5 = 50.000; 12 × 1.000 = 12.000.
        self.assertEqual(services["01.01"]["total_cost"], "50000.00")
        self.assertEqual(services["02.01"]["total_cost"], "12000.00")
        codes = [issue["code"] for issue in data["issues"]]
        self.assertIn("SERVICE_ITEM_NOT_PLANNED", codes)

    def test_orcamento_finalizado_trava_os_planos(self):
        plan = self.create_plan("2026")
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.client.patch(f"/work-plans/{plan.pk}", {"name": "X"}, format="json").status_code, 409)
        self.assertEqual(self.client.put(f"/work-plans/{plan.pk}/services", {"services": []}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(f"/work-plans/{plan.pk}").status_code, 409)


class WorkPlanScheduleTests(WorkPlanTestCase):
    def put_schedule(self, plan, start, duration, distributions=None):
        body = {"duration_months": duration, "start_month": start}
        if distributions:
            body["distributions"] = distributions
        response = self.client.put(f"/work-plans/{plan.pk}/schedule", body, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_cronograma_do_plano_so_com_os_servicos_medidos(self):
        plan = self.create_plan("2026")
        self.measure_default(plan)
        self.assertIsNone(self.client.get(f"/work-plans/{plan.pk}/schedule").data["schedule"])
        data = self.put_schedule(
            plan, "2026-01-01", 2, [{"service_id": self.mowing.pk, "percentages": ["25", "75"]}]
        )["schedule"]
        services = {s["code"]: s for s in data["services"]}
        self.assertEqual(set(services), {"01.01", "02.01"})
        self.assertEqual(services["01.01"]["quantity"], "400.0000")
        self.assertEqual(services["01.01"]["values"], ["12500.00", "37500.00"])
        self.assertEqual(services["02.01"]["values"], ["6000.00", "6000.00"])
        self.assertEqual(data["totals"]["total_value"], "62000.00")

        other = self.client.put(
            f"/work-plans/{plan.pk}/schedule",
            {"duration_months": 1, "start_month": "2026-01-01",
             "distributions": [{"service_id": self.idle.pk, "percentages": ["100"]}]},
            format="json",
        )
        self.assertEqual(other.status_code, 400)

    def test_cronograma_do_orcamento_e_a_soma_dos_planos(self):
        first = self.create_plan("2026")
        self.measure_default(first)
        second = self.create_plan("2027", start="2027-01-01", end="2027-12-31", mode="REPEAT", source_plan_id=first.pk)
        self.create_plan("2028", start="2028-01-01", end="2028-12-31")
        self.put_schedule(first, "2026-12-01", 2)
        self.put_schedule(second, "2027-01-01", 1)
        self.use_work_plans()

        data = self.client.get(f"/budgets/{self.budget.pk}/schedule").data
        self.assertTrue(data["aggregated"])
        schedule = data["schedule"]
        self.assertEqual(schedule["start_month"], "2026-12-01")
        self.assertEqual(schedule["duration_months"], 2)
        services = {s["code"]: s for s in schedule["services"]}
        # 2026: 50.000 em dez/26 e jan/27 (metade cada); 2027: 50.000 em jan/27.
        self.assertEqual(services["01.01"]["values"], ["25000.00", "75000.00"])
        self.assertEqual(services["01.01"]["percentages"], ["25.0000", "75.0000"])
        self.assertEqual(services["01.01"]["quantity"], "800.0000")
        self.assertEqual(schedule["totals"]["total_value"], "124000.00")
        self.assertIn("WORK_PLAN_WITHOUT_SCHEDULE", [i["code"] for i in data["issues"]])

        refused = self.client.put(
            f"/budgets/{self.budget.pk}/schedule", {"duration_months": 1, "start_month": "2026-01-01"}, format="json"
        )
        self.assertEqual(refused.status_code, 409)

    def test_digitadas_sem_cronograma_proprio_adota_os_meses_dos_planos(self):
        patcher = patch("app.api.schedule_views.get_calculate_budget", side_effect=fake_calculate)
        patcher.start()
        self.addCleanup(patcher.stop)
        first = self.create_plan("2026")
        self.measure_default(first)
        second = self.create_plan("2027", start="2027-01-01", end="2027-12-31", mode="REPEAT", source_plan_id=first.pk)
        self.put_schedule(first, "2026-12-01", 2)
        self.put_schedule(second, "2027-01-01", 1)

        data = self.client.get(f"/budgets/{self.budget.pk}/schedule").data
        self.assertTrue(data["aggregated"])  # só leitura
        self.assertTrue(data["plans_calendar"])
        schedule = data["schedule"]
        self.assertEqual(schedule["start_month"], "2026-12-01")
        services = {s["code"]: s for s in schedule["services"]}
        self.assertNotIn("03.01", services)  # fora dos planos
        # Percentuais dos planos (25/75) sobre o valor do orçamento (quantidade digitada 1).
        self.assertEqual(services["01.01"]["percentages"], ["25.0000", "75.0000"])
        self.assertEqual(Decimal(services["01.01"]["quantity"]), 1)
        self.assertEqual(services["01.01"]["values"], ["31.25", "93.75"])
        self.assertEqual(schedule["totals"]["total_value"], "1125.00")

        # Com cronograma próprio, vale o do orçamento.
        own = self.client.put(
            f"/budgets/{self.budget.pk}/schedule", {"duration_months": 1, "start_month": "2026-01-01"}, format="json"
        )
        self.assertEqual(own.status_code, 200, own.data)
        self.assertNotIn("plans_calendar", own.data)


class ServiceGroupAPITests(WorkPlanTestCase):
    def test_cria_grupo_liga_servico_e_aparece_no_orcamento(self):
        response = self.client.post(
            f"/budgets/{self.budget.pk}/service-groups", {"code": "02", "description": "Drenagem", "position": 2}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        group_id = response.data["id"]
        repeated = self.client.post(
            f"/budgets/{self.budget.pk}/service-groups", {"code": "02", "description": "Outro"}, format="json"
        )
        self.assertEqual(repeated.status_code, 400)

        moved = self.client.patch(f"/services/{self.monthly.pk}", {"group_id": group_id}, format="json")
        self.assertEqual(moved.data["group_id"], group_id)
        detail = self.client.get(f"/budgets/{self.budget.pk}").data
        self.assertEqual([g["code"] for g in detail["service_groups"]], ["01", "02"])
        self.assertEqual(detail["quantity_source"], "MANUAL")

        patched = self.client.patch(f"/service-groups/{group_id}", {"description": "Drenagem superficial"}, format="json")
        self.assertEqual(patched.data["description"], "Drenagem superficial")
        self.assertEqual(self.client.delete(f"/service-groups/{group_id}").status_code, 204)
        self.assertIsNone(BudgetService.objects.get(pk=self.monthly.pk).group_id)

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
