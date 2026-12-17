from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, BudgetComposition, BudgetService, Project
from app.ports.composition_calculator import ValuedComposition, ValuedInput
from mobilization.adapters.pricebook_equipment import EquipmentPrice
from mobilization.models import BudgetMobilization, MobilizationEquipment
from occurrences.models import Supplier, SupplierLocation
from quotations.domain.sicro import PricebookError

URL = "/budgets/{}/mobilization"


def equipment(code, description, chp, chi):
    return ValuedInput(
        group="EQ", code=code, description=description, unit="h",
        quantity=Decimal("1"), unit_price=None,
        productive_quantity=Decimal("0.5"), unproductive_quantity=Decimal("0.5"),
        productive_price=Decimal(chp), unproductive_price=Decimal(chi),
        total_cost=Decimal("1"),
    )


VALUED = {
    "C1": ValuedComposition(
        composition_id="C1", reference_base_date="2023-07-01",
        unit_cost=Decimal("1"), inputs_cost=Decimal("1"), fic_cost=Decimal("0"), unallocated_cost=Decimal("0"),
        inputs=(
            equipment("E9524", "Motoniveladora - 93 kW", "300", "100"),
            equipment("E9571", "Caminhão basculante com capacidade de 10 m³ - 188 kW", "200", "80"),
        ),
    ),
    "C2": ValuedComposition(
        composition_id="C2", reference_base_date="2023-07-01",
        unit_cost=Decimal("1"), inputs_cost=Decimal("1"), fic_cost=Decimal("0"), unallocated_cost=Decimal("0"),
        inputs=(equipment("E9524", "Motoniveladora - 93 kW", "300", "100"),),
    ),
}


class FakeInputs:
    def value_inputs(self, *, composition_id, reference_base_date, **context):
        return VALUED[composition_id]


class FakePrices:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def prices(self, codes, *, uf, data_base, type_system):
        self.calls.append((sorted(codes), uf, data_base, type_system))
        if self.error:
            raise self.error
        table = {
            "E9665": ("Cavalo mecânico com semi-reboque e capacidade de 35 t - 210 kW", "374.0850"),
            "E9666": ("Cavalo mecânico com semi-reboque e capacidade de 45 t - 295 kW", "404.1817"),
        }
        return {
            code: EquipmentPrice(code, description, Decimal(price), Decimal("100"))
            for code, (description, price) in table.items()
            if code in codes
        }


class MobilizationAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC",
            type_system="ON", monetary_base_date="2023-07-01",
        )
        service = BudgetService.objects.create(
            budget=self.budget, code="S1", description="S", unit="m", quantity=Decimal("10")
        )
        for code in ("C1", "C2"):
            BudgetComposition.objects.create(
                budget=self.budget, service=service, composition_id=code,
                reference_base_date="2023-07-01", factor=Decimal("1"),
            )
        self.prices = FakePrices()
        for target, value in (
            ("mobilization.api.views.get_composition_inputs", FakeInputs()),
            ("mobilization.api.views.get_equipment_prices", self.prices),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def url(self):
        return URL.format(self.budget.pk)

    def test_lista_equipamentos_das_composicoes_com_padroes(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual([item["code"] for item in data["equipments"]], ["E9571", "E9524"])
        truck, grader = data["equipments"]
        self.assertEqual(truck["mode"], "SELF_PROPELLED")
        self.assertIsNone(truck["transporter"])
        self.assertEqual(grader["mode"], "TRANSPORTED")
        self.assertEqual(grader["transporter"]["code"], "E9665")
        self.assertEqual(grader["composition_codes"], ["C1", "C2"])
        self.assertTrue(grader["default"])
        self.assertEqual(data["route"]["speed_pv"], "40.00")
        # Sem distância: custo zero e aviso.
        self.assertEqual(data["total_cost"], "0")
        self.assertEqual([issue["code"] for issue in data["issues"]], ["MOBILIZATION_WITHOUT_ROUTE"])
        self.assertIn("E9687", [item["code"] for item in data["transporters"]])
        self.assertEqual(self.prices.calls[0][1:], ("DF", "2023-07-01", "ON"))

    def test_grava_rota_e_equipamentos_e_calcula(self):
        response = self.client.put(
            self.url(),
            {
                "origin": "Base",
                "km_pv": "80",
                "loading_hours": "1",
                "equipments": [
                    {"code": "E9524", "quantity": 2, "mode": "TRANSPORTED", "transporter_code": "E9666"},
                    {"code": "E9571", "quantity": 3, "mode": "SELF_PROPELLED"},
                ],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertEqual(data["route"]["one_way_hours"], "2.0000")
        truck, grader = data["equipments"]
        # Motoniveladora: (2×2+1) × 404,1817 + (2+1) × 100 = 2.320,9085 → 2.320,91 × 2.
        self.assertEqual(grader["transporter"]["code"], "E9666")
        self.assertEqual(grader["trip_cost"], "2320.91")
        self.assertEqual(grader["mobilization_cost"], "4641.82")
        # Caminhão: 2 h × 200 × 3 = 1.200,00.
        self.assertEqual(truck["mobilization_cost"], "1200.00")
        self.assertEqual(data["mobilization_cost"], "5841.82")
        self.assertEqual(data["total_cost"], "11683.64")
        self.assertEqual(data["issues"], [])
        self.assertTrue(data["complete"])

        # Voltar ao padrão apaga o que foi gravado do equipamento.
        response = self.client.put(self.url(), {"equipments": [{"code": "E9524", "default": True}]}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MobilizationEquipment.objects.filter(equipment_code="E9524").exists())
        self.assertEqual(BudgetMobilization.objects.get(budget=self.budget).km_pv, Decimal("80"))

    def test_local_de_origem_das_ocorrencias(self):
        supplier = Supplier.objects.create(legal_name="Construtora")
        location = SupplierLocation.objects.create(
            supplier=supplier, name="Canteiro", municipality="Sobradinho", state="DF"
        )
        response = self.client.put(self.url(), {"supplier_location_id": location.pk}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["route"]["origin"], "Canteiro — Sobradinho/DF")
        self.assertEqual(response.data["route"]["supplier_location_id"], location.pk)

        location.active = False
        location.save()
        response = self.client.put(self.url(), {"supplier_location_id": location.pk}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_validacoes(self):
        cases = [
            {"speed_pv": "0"},
            {"km_pv": "-1"},
            {"default_transporter_code": "X1"},
            {"equipments": [{"code": "E9524"}]},
            {"equipments": [{"code": "E9524", "mode": "EXCLUDED"}, {"code": "E9524", "mode": "EXCLUDED"}]},
        ]
        for body in cases:
            with self.subTest(body=body):
                response = self.client.put(self.url(), body, format="json")
                self.assertEqual(response.status_code, 400, response.data)

    def test_pricebook_fora_deixa_o_total_vazio(self):
        self.prices.error = PricebookError("pricebook fora do ar")
        response = self.client.put(self.url(), {"km_pv": "40"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["total_cost"])
        self.assertFalse(response.data["complete"])
        codes = {issue["code"] for issue in response.data["issues"]}
        self.assertEqual(codes, {"PRICEBOOK_UNAVAILABLE", "MOBILIZATION_PRICE_MISSING"})

    def test_finalizado_nao_muda_e_leitura_nao_grava(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.put(self.url(), {"km_pv": "1"}, format="json").status_code, 403)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        self.budget.status = Budget.Status.FINALIZED
        self.budget.save()
        self.assertEqual(self.client.put(self.url(), {"km_pv": "1"}, format="json").status_code, 409)
