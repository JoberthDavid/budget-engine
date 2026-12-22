from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, BudgetComposition, BudgetService, Project
from app.ports.composition_calculator import ValuedComposition, ValuedInput
from mobilization.adapters.pricebook_equipment import EquipmentPrice
from bdi.models import BDI, BDIMethod, BudgetBDI
from mobilization.models import BudgetMobilization, MobilizationComposition, MobilizationEquipment
from own_items.models import OwnItem
from work_plans.models import WorkPlan, WorkPlanService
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


# A composição própria da mobilização, quando já está no orçamento: os
# veículos dela não podem voltar à lista de equipamentos da tela.
OWN = ValuedComposition(
    composition_id="PC-0001", reference_base_date="2023-07-01",
    unit_cost=Decimal("1"), inputs_cost=Decimal("1"), fic_cost=Decimal("0"), unallocated_cost=Decimal("0"),
    inputs=(equipment("E9666", "Cavalo mecânico com semi-reboque e capacidade de 45 t - 295 kW", "404", "100"),),
)


class FakeInputs:
    def value_inputs(self, *, composition_id, reference_base_date, **context):
        return VALUED.get(composition_id, OWN)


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


class MobilizationBase(TestCase):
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


class MobilizationAPITests(MobilizationBase):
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
        # Motoniveladora: (2×2+1) × 404,1817 = 2.020,9085 → 2.020,91 × 2.
        # O CHI do equipamento transportado não entra no custo.
        self.assertEqual(grader["transporter"]["code"], "E9666")
        self.assertEqual(grader["trip_cost"], "2020.91")
        self.assertEqual(grader["mobilization_cost"], "4041.82")
        # Caminhão: 2 h × 200 × 3 = 1.200,00.
        self.assertEqual(truck["mobilization_cost"], "1200.00")
        self.assertEqual(data["mobilization_cost"], "5241.82")
        self.assertEqual(data["total_cost"], "10483.64")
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


class MobilizationCompositionTests(MobilizationBase):
    """Gravar a mobilização cria a composição dos veículos no orçamento."""

    BODY = {
        "km_pv": "80",
        "loading_hours": "1",
        "equipments": [
            {"code": "E9524", "quantity": 2, "mode": "TRANSPORTED", "transporter_code": "E9666"},
            {"code": "E9571", "quantity": 3, "mode": "SELF_PROPELLED"},
        ],
    }

    def put(self, body=None):
        response = self.client.put(self.url(), body or self.BODY, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def rows(self, record):
        return {
            item.code: (item.input_group, item.unit, item.quantity, item.input_use)
            for item in record.main.composition_items.all()
        }

    def test_cria_composicao_servico_e_fator_ao_gravar(self):
        self.assertIsNone(self.client.get(self.url()).data["composition"]["main_code"])
        data = self.put()
        block = data["composition"]
        self.assertTrue(block["created"])
        self.assertTrue(block["in_budget"])
        self.assertEqual(block["service_code"], "MOB")
        record = MobilizationComposition.objects.get(budget=self.budget)
        main = record.main
        self.assertEqual(block["main_code"], main.code)
        self.assertEqual((main.kind, main.unit, main.production), (OwnItem.Kind.COMPOSITION, "un", Decimal("1")))
        # Transportador: (2×2+1) h × 2 equipamentos × 2 (ida e volta) = 20 h.
        # Autopropelido: 2 h × 3 × 2 = 12 h. Utilização 1 (custo produtivo).
        self.assertEqual(self.rows(record), {
            "E9571": ("EQ", "h", Decimal("12.0000000"), Decimal("1.000000")),
            "E9666": ("EQ", "h", Decimal("20.0000000"), Decimal("1.000000")),
        })
        service = BudgetService.objects.get(pk=block["service_id"])
        self.assertEqual((service.quantity, service.unit), (Decimal("1"), "un"))
        link = service.compositions.get()
        self.assertEqual((link.composition_id, link.factor), (main.code, Decimal("1")))
        self.assertIsNone(link.budget_bdi_id)
        # Os veículos da própria composição não entram na lista da tela.
        self.assertEqual([item["code"] for item in data["equipments"]], ["E9571", "E9524"])

    def test_gravar_de_novo_atualiza_as_linhas_e_mantem_o_servico(self):
        first = self.put()["composition"]
        service = BudgetService.objects.get(pk=first["service_id"])
        link = service.compositions.get()
        link.factor = Decimal("0.5")
        link.save()

        second = self.put({"equipments": [{"code": "E9524", "quantity": 0, "mode": "TRANSPORTED"}]})
        block = second["composition"]
        self.assertFalse(block["created"])
        self.assertEqual((block["main_code"], block["service_id"]), (first["main_code"], first["service_id"]))
        record = MobilizationComposition.objects.get(budget=self.budget)
        self.assertEqual(set(self.rows(record)), {"E9571"})
        self.assertEqual(BudgetService.objects.filter(budget=self.budget, code="MOB").count(), 1)
        # O fator ajustado pelo usuário fica.
        link.refresh_from_db()
        self.assertEqual(link.factor, Decimal("0.5"))

    def test_sem_rota_nao_cria(self):
        data = self.put({"origin": "Base"})
        self.assertIsNone(data["composition"]["main_code"])
        self.assertIn("nenhum veículo", data["composition"]["messages"][0])
        self.assertFalse(MobilizationComposition.objects.exists())

    def test_calculo_incompleto_nao_cria(self):
        self.prices.error = PricebookError("pricebook fora do ar")
        data = self.put()
        self.assertIn("incompleto", data["composition"]["messages"][0])
        self.assertFalse(MobilizationComposition.objects.exists())

    def test_bdi_unico_do_orcamento(self):
        link = BudgetBDI.objects.create(budget=self.budget, bdi=BDI.objects.create(
            name="BDI", slug="bdi-mob", method=BDIMethod.objects.create(method="SICRO")
        ))
        block = self.put()["composition"]
        composition = BudgetService.objects.get(pk=block["service_id"]).compositions.get()
        self.assertEqual(composition.budget_bdi_id, link.pk)

    def test_entra_no_primeiro_plano_de_trabalho(self):
        self.budget.quantity_source = Budget.QuantitySource.WORK_PLANS
        self.budget.save()
        first = WorkPlan.objects.create(
            budget=self.budget, name="Ano 1", start_date="2024-01-01", end_date="2024-12-31"
        )
        WorkPlan.objects.create(
            budget=self.budget, name="Ano 2", start_date="2025-01-01", end_date="2025-12-31"
        )
        block = self.put()["composition"]
        item = WorkPlanService.objects.get(service_id=block["service_id"])
        self.assertEqual(item.plan, first)
        self.assertEqual(item.quantity_mode, WorkPlanService.QuantityMode.DIRECT)
        self.assertEqual((item.direct_quantity, item.quantity), (Decimal("1"), Decimal("1")))
        self.assertIn("Ano 1", " ".join(block["messages"]))
        self.assertEqual(BudgetService.objects.get(pk=block["service_id"]).quantity, Decimal("1"))

        # Gravar de novo não mede outra vez.
        self.put()
        self.assertEqual(WorkPlanService.objects.filter(service_id=block["service_id"]).count(), 1)

    def test_soma_dos_planos_sem_plano_avisa(self):
        self.budget.quantity_source = Budget.QuantitySource.WORK_PLANS
        self.budget.save()
        block = self.put()["composition"]
        self.assertIn("não há plano", " ".join(block["messages"]))
