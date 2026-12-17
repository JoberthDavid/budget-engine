from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.application.calculate_budget import CalculateBudget
from app.models import Budget, BudgetComposition, BudgetService, Project
from app.ports.bdi_provider import BudgetBDIFactor
from app.ports.composition_calculator import CalculatedComposition, CompositionNotFoundError
from bdi.models import BDI, BDIMethod, BudgetBDI

UNIT_COSTS = {"1416201": Decimal("0.17"), "0307731": Decimal("80.00")}


class FakeCalculator:
    def __init__(self):
        self.calls = []

    def calculate(self, *, composition_id, reference_base_date, monetary_base_date, **_):
        self.calls.append((composition_id, reference_base_date, monetary_base_date))
        if composition_id not in UNIT_COSTS:
            raise CompositionNotFoundError(f"Composição não encontrada: {composition_id}")
        return CalculatedComposition(composition_id, reference_base_date, UNIT_COSTS[composition_id])


class FakeBDIProvider:
    def factor(self, *, budget_id, budget_bdi_id):
        return BudgetBDIFactor(
            budget_bdi_id=budget_bdi_id,
            name="BDI",
            pv_over_cd=Decimal("1.25"),
            bdi_over_cd=Decimal("25"),
        )


class BudgetABCCompositionsAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project,
            source_file_uf="df",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2023-07-01",
        )
        bdi = BDI.objects.create(name="BDI", slug="bdi", method=BDIMethod.objects.create(method="SICRO"))
        self.link = BudgetBDI.objects.create(budget=self.budget, bdi=bdi)
        s1 = BudgetService.objects.create(
            budget=self.budget, code="S1", description="Serviço 1", unit="m", quantity=Decimal("100")
        )
        s2 = BudgetService.objects.create(
            budget=self.budget, code="S2", description="Serviço 2", unit="m", quantity=Decimal("2")
        )
        self.add(s1, "1416201", "1", bdi=self.link)
        self.add(s1, "0307731", "0.5")
        self.add(s2, "1416201", "10")
        self.calculator = FakeCalculator()
        patcher = patch(
            "app.api.abc_views.get_calculate_budget",
            return_value=CalculateBudget(self.calculator, FakeBDIProvider()),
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

    def url(self, query=""):
        return f"/budgets/{self.budget.pk}/abc/compositions{query}"

    def test_curva_do_orcamento_gravado(self):
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        curve = body["curve"]
        # 0307731: 100 × 0,5 × 80,00 = 4000,00; 1416201: 100 × 1 × 0,17 + 2 × 10 × 0,17 = 17,00 + 3,40.
        self.assertEqual(
            [(i["composition_id"], i["quantity"], i["total_cost"], i["classification"]) for i in curve["items"]],
            [("0307731", "50.000000", "4000.00", "A"), ("1416201", "120.000000", "20.40", "C")],
        )
        self.assertEqual(curve["items"][0]["participation"], "99.4926")
        self.assertEqual(curve["items"][1]["accumulated_participation"], "100.0000")
        # 17,00 com BDI de 25 % + 3,40 sem BDI.
        self.assertEqual(curve["items"][1]["total_price"], "24.65")
        self.assertEqual(curve["items"][1]["service_codes"], ["S1", "S2"])
        self.assertEqual(curve["total_cost"], "4020.40")
        self.assertEqual(curve["composition_count"], 2)
        self.assertEqual(curve["a_limit"], "80")
        self.assertEqual(body["monetary_base_date"], "2023-07-01")
        self.assertEqual({i["code"] for i in body["issues"]}, {"COMPOSITION_WITHOUT_BDI"})
        # Cada linha do orçamento é calculada; a UF vai em maiúsculas.
        self.assertEqual(len(self.calculator.calls), 3)

    def test_limites_pela_query(self):
        body = self.client.get(self.url("?a_limit=99.5&b_limit=99.9")).json()
        self.assertEqual([i["classification"] for i in body["curve"]["items"]], ["A", "A"])
        self.assertEqual(body["curve"]["classes"][0], {
            "classification": "A", "count": 2, "total_cost": "4020.40", "participation": "100.0000",
        })

    def test_limites_invalidos(self):
        for query in ("?a_limit=x", "?a_limit=96", "?b_limit=120"):
            response = self.client.get(self.url(query))
            self.assertEqual(response.status_code, 400, query)

    def test_sem_custo_nao_ha_curva(self):
        self.add(BudgetService.objects.get(code="S2"), "9999999", "1")

        body = self.client.get(self.url()).json()

        self.assertIsNone(body["curve"])
        self.assertIn("COMPOSITION_CALCULATION_ERROR", [i["code"] for i in body["issues"]])

    def test_exige_escopo_de_leitura(self):
        self.authenticate("budgets:budgets:update")
        self.assertEqual(self.client.get(self.url()).status_code, 403)

    def test_orcamento_inexistente(self):
        response = self.client.get("/budgets/999/abc/compositions")
        self.assertEqual(response.status_code, 404)
