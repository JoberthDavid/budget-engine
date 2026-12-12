from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.application.calculate_budget import CalculateBudget
from app.domain.models import BudgetCalculationRequest, CompositionItemInput, ServiceItemInput
from app.models import Budget, BudgetComposition, BudgetService, Project
from app.ports.composition_calculator import CalculatedComposition
from bdi.models import BDI, BDIMethod, BudgetBDI
from transports.adapters.cache import TransportFactorsCache
from transports.application import EmbeddedTransportCosts
from transports.domain.report import TransportFactor
from transports.models import BudgetTransportConfig, CompositionTransportsCache, ServiceTransportRoute


def factor(item, via, code, value):
    return TransportFactor(
        item_code=item,
        item_description="Areia média lavada",
        item_unit="m³",
        item_group="MA",
        via=via,
        transport_code=code,
        transport_description=f"Transporte {via}",
        transport_unit="tkm",
        factor=Decimal(value),
    )


FACTORS = {
    "C1": [factor("M0082", "LN", "T-LN", "1.5"), factor("M0082", "PV", "T-PV", "1.5")],
}
PRICES = {"C1": Decimal("10.00"), "T-LN": Decimal("2.00"), "T-PV": Decimal("1.00")}


class FakeEngine:
    def __init__(self):
        self.factor_calls = []
        self.price_calls = []

    def transport_factors(self, *, composition_id, reference_base_date, **_):
        self.factor_calls.append((composition_id, reference_base_date))
        return FACTORS.get(composition_id, [])

    def calculate(self, *, composition_id, reference_base_date, **_):
        self.price_calls.append(composition_id)
        return CalculatedComposition(composition_id, reference_base_date, PRICES[composition_id])


class TransportAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": ["budgets:budgets:read", "budgets:budgets:update"]},
        )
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
        self.s1 = self.service("S1", "100", "1")
        self.s2 = self.service("S2", "10", "2")

        self.engine = FakeEngine()
        for name, value in (
            ("get_transport_factors", self.engine),
            ("get_transport_factors_cache", TransportFactorsCache()),
        ):
            patcher = patch(f"transports.api.views.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def service(self, code, quantity, composition_factor):
        service = BudgetService.objects.create(
            budget=self.budget, code=code, description=code, unit="m³", quantity=Decimal(quantity)
        )
        BudgetComposition.objects.create(
            budget=self.budget,
            service=service,
            composition_id="C1",
            reference_base_date="2023-07-01",
            factor=Decimal(composition_factor),
            budget_bdi=self.link,
        )
        return service

    def url(self, suffix=""):
        return f"/budgets/{self.budget.pk}/transports{suffix}"

    def put_route(self, service, **values):
        return self.client.put(
            self.url("/routes"),
            {"routes": [{"service_id": service.pk, "item_code": "M0082", **values}]},
            format="json",
        )

    def test_relatorio_momento_e_dmt_por_servico_e_material(self):
        response = self.put_route(self.s1, origin="Areal", destination="Obra", km_ln="2", km_pv="30")

        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["mode"], "EMBEDDED")
        s1, s2 = body["services"]
        item = s1["items"][0]
        # 100 × 1 × 1,5 t = 150 t; 150 × 2 + 150 × 30 = 4800 t·km.
        self.assertEqual((item["mass_per_unit"], item["mass"], item["momentum"], item["dmt"]),
                         ("1.500000", "150.000000", "4800.000000", "32.000"))
        self.assertEqual(item["route"]["origin"], "Areal")
        self.assertEqual([(t["via"], t["km"], t["momentum"]) for t in item["transports"]],
                         [("LN", "2.000", "300.000000"), ("PV", "30.000", "4500.000000")])
        self.assertIsNone(s2["items"][0]["route"])
        self.assertEqual(s2["items"][0]["mass"], "30.000000")
        material = body["materials"][0]
        # DMT ponderada pela massa: 4800 ÷ (150 + 30).
        self.assertEqual((material["mass"], material["momentum"], material["dmt"]),
                         ("180.000000", "4800.000000", "26.667"))
        self.assertEqual(material["services_without_route"], 1)
        self.assertEqual([(t["transport_code"], t["momentum"]) for t in body["transports"]],
                         [("T-LN", "300.000000"), ("T-PV", "4500.000000")])
        self.assertEqual([i["code"] for i in body["issues"]], ["TRANSPORT_WITHOUT_ROUTE"])

    def test_fatores_ficam_em_cache_e_refresh_recalcula(self):
        self.client.get(self.url())
        self.client.get(self.url())
        self.assertEqual(self.engine.factor_calls, [("C1", "2023-07-01")])
        self.assertEqual(CompositionTransportsCache.objects.count(), 1)

        self.client.get(self.url("?refresh=true"))
        self.assertEqual(len(self.engine.factor_calls), 2)

    def test_rota_vazia_e_apagada_e_servico_de_outro_orcamento_e_recusado(self):
        self.put_route(self.s1, km_pv="10")
        self.assertEqual(ServiceTransportRoute.objects.count(), 1)

        self.put_route(self.s1, origin="", km_pv="0")
        self.assertEqual(ServiceTransportRoute.objects.count(), 0)

        response = self.client.put(
            self.url("/routes"),
            {"routes": [{"service_id": 99999, "item_code": "M0082", "km_pv": "1"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_modo_servicos_gera_atualiza_e_remove_os_servicos_de_transporte(self):
        self.put_route(self.s1, km_ln="2", km_pv="30")
        self.assertEqual(self.client.post(self.url("/services")).status_code, 409)

        self.client.patch(self.url(), {"mode": "SERVICES"}, format="json")
        response = self.client.post(self.url("/services"))

        self.assertEqual(response.status_code, 200, response.content)
        generated = {s["code"]: s["quantity"] for s in response.json()["generated_services"]}
        self.assertEqual(generated, {"T-LN": "300.000000", "T-PV": "4500.000000"})
        service = BudgetService.objects.get(budget=self.budget, generated_transport_code="T-PV")
        composition = service.compositions.get()
        self.assertEqual((composition.composition_id, composition.factor, composition.budget_bdi_id),
                         ("T-PV", Decimal("1"), self.link.pk))
        # Os serviços gerados não entram no relatório.
        self.assertEqual([s["code"] for s in response.json()["services"]], ["S1", "S2"])

        self.put_route(self.s1, km_ln="0", km_pv="10")
        self.client.post(self.url("/services"))
        generated = BudgetService.objects.filter(budget=self.budget).exclude(generated_transport_code="")
        self.assertEqual([(s.code, s.quantity) for s in generated], [("T-PV", Decimal("1500.000000"))])
        self.assertEqual(generated[0].pk, service.pk)

        self.client.patch(self.url(), {"mode": "EMBEDDED"}, format="json")
        self.assertFalse(BudgetService.objects.exclude(generated_transport_code="").exists())

    def test_orcamento_finalizado_nao_muda(self):
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.put_route(self.s1, km_pv="1").status_code, 409)
        self.assertEqual(self.client.patch(self.url(), {"mode": "SERVICES"}, format="json").status_code, 409)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def calculate(self):
        request = BudgetCalculationRequest(
            budget_id=str(self.budget.pk),
            project_id="1",
            source_file_uf="DF",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2023-07-01",
            services=tuple(
                ServiceItemInput(
                    id=str(service.pk),
                    code=service.code,
                    description=service.code,
                    unit="m³",
                    quantity=service.quantity,
                    compositions=(CompositionItemInput("C1", "2023-07-01", factor),),
                )
                for service, factor in ((self.s1, Decimal("1")), (self.s2, Decimal("2")))
            ),
        )
        use_case = CalculateBudget(
            self.engine,
            transport_costs=EmbeddedTransportCosts(self.engine, self.engine, TransportFactorsCache()),
        )
        return use_case.execute(request)

    def test_modo_composicoes_soma_o_transporte_ao_custo_unitario(self):
        self.put_route(self.s1, km_ln="2", km_pv="30")

        _, budget, issues = self.calculate()

        self.assertEqual({i.code for i in issues}, {"COMPOSITION_WITHOUT_BDI"})
        s1, s2 = budget.services
        # 1,5 × 2 × 2,00 + 1,5 × 30 × 1,00 = 51,00 por unidade de C1.
        self.assertEqual(s1.compositions[0].transport_unit_cost, Decimal("51.0000"))
        self.assertEqual(s1.compositions[0].unit_cost, Decimal("61.0000"))
        self.assertEqual(s1.total_cost, Decimal("6100.00"))
        self.assertEqual(s2.compositions[0].transport_unit_cost, Decimal("0"))
        self.assertEqual(s2.total_cost, Decimal("200.00"))

    def test_modo_servicos_ou_sem_rota_nao_altera_o_calculo(self):
        _, budget, _ = self.calculate()
        self.assertEqual(budget.services[0].total_cost, Decimal("1000.00"))
        self.assertEqual(self.engine.factor_calls, [])

        self.put_route(self.s1, km_pv="30")
        BudgetTransportConfig.objects.create(budget=self.budget, mode="SERVICES")
        _, budget, _ = self.calculate()
        self.assertEqual(budget.services[0].total_cost, Decimal("1000.00"))
