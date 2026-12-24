"""Composição do canteiro pela Equação 16 (Manual de Custos, Vol. 06, 3.6.4).

O exemplo é a planilha do DNIT (BR-060/GO, abr/26): P = 24, n = 120,
k2 = 1,11, FEAT = 3%, CMCC (GO) = 2.016,41, Cp = 2,265 e CCC = 493.899,74.
"""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.adapters.pricebook_canteiro import InstallationReference
from app.models import Budget, BudgetSchedule, CanteiroComposition, Project
from own_items.models import OwnItemPrice
from work_plans.models import WorkPlan, WorkPlanService

D = Decimal

# (id, contêiner, área, quantidade, preço CCi da planilha)
EXAMPLE = [
    (1, "M0066", "29.740", 1, "125030.0304"),   # escritório
    (2, "M0057", "29.720", 1, "112492.5304"),   # almoxarifado
    (3, "M0057", "29.720", 1, "112492.5304"),   # depósito
    (4, "M0057", "29.720", 1, "112492.5304"),   # laboratório
    (5, "M0057", "29.720", 1, "112492.5304"),   # refeitório
    (6, "M0058", "29.720", 1, "117507.5304"),   # refeitório
    (7, "M0059", "14.860", 0, "52986.5152"),    # alojamentos
    (8, "M0041", "14.860", 1, "98123.6426"),    # banheiros
    (9, "M0042", "14.860", 1, "35734.9152"),    # oficina
    (10, "M0071", "7.440", 1, "38431.5073"),    # guarita
]
PRICES = {code: D(price) for _pk, code, _area, _qty, price in EXAMPLE}
CMCC = D("2016.41")


class FakeCatalog:
    def installations(self, nature):
        return {
            pk: InstallationReference(
                id=pk, code=f"I{pk}", name=f"Instalação {pk}", container_code=code,
                container_description=f"Contêiner {code}", unit_area_m2=D(area), position=pk,
            )
            for pk, code, area, _qty, _price in EXAMPLE
        }


class FakePrices:
    def __init__(self, missing=()):
        self.missing = set(missing)

    def prices(self, codes, *, uf, data_base):
        from quotations.domain.sicro import SicroPrice

        return {
            code: SicroPrice(code, f"Contêiner {code}", "un", PRICES[code], uf, data_base)
            for code in codes if code not in self.missing
        }


class CanteiroCompositionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": ["budgets:budgets:read", "budgets:budgets:update"], "superuser": True},
        )
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="GO", methodology="SC",
            type_system="ON", monetary_base_date="2026-04-01",
        )
        BudgetSchedule.objects.create(budget=self.budget, start_month="2026-05-01", duration_months=24)
        patcher = patch("app.api.canteiro_views.get_canteiro_catalog", return_value=FakeCatalog())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.prices = FakePrices()
        patcher = patch("app.canteiro_composition.get_sicro_prices", side_effect=lambda: self.prices)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = f"/budgets/{self.budget.pk}/canteiro"

    def save(self, **body):
        response = self.client.put(self.url, {
            # Cp = 226,5 / 100 = 2,265.
            "manual_segment_length_km": "226.5",
            "cmcc": str(CMCC),
            "cmcc_source": "CUB/GO abr/26",
            "installations": [{"catalog_installation_id": pk, "quantity": qty} for pk, _c, _a, qty, _p in EXAMPLE],
            **body,
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response

    def create(self):
        return self.client.post(f"{self.url}/composition", format="json")

    def test_avisa_conteiner_sem_preco_no_sicro(self):
        from input_values.models import BudgetInputValue

        self.prices = FakePrices(missing={"M0071", "M0042"})
        BudgetInputValue.objects.create(budget=self.budget, code="M0042", group="MA", unit="un", value=D("100"))
        self.save()
        messages = self.create().data["composition"]["messages"]
        warnings = [text for text in messages if "não tem preço no SICRO" in text]
        self.assertEqual(len(warnings), 1)
        self.assertIn("M0071", warnings[0])
        self.assertIn("GO abr/2026", warnings[0])
        self.assertIn("Valores de insumo", warnings[0])

    def test_reproduz_a_planilha_do_dnit(self):
        saved = self.save().data
        self.assertEqual(saved["land_area_m2"], D("431.00"))
        self.assertEqual(saved["composition"]["missing"], [])

        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        record = CanteiroComposition.objects.get(budget=self.budget)
        items = {item.code: item for item in record.main.composition_items.all()}
        cmcc_code = record.cmcc_item.code

        # Contêiner: P/n × k2 × Cp = 24/120 × 1,11 × 2,265 = 0,502830 por unidade.
        self.assertEqual(items["M0066"].quantity, D("0.5028300"))
        self.assertEqual(items["M0057"].quantity, D("2.0113200"))
        self.assertNotIn("M0059", items)
        # Terreno: AT × FEAT × Cp = 431 × 0,03 × 2,265.
        self.assertEqual(items[cmcc_code].quantity, D("29.2864500"))
        self.assertEqual(items[cmcc_code].unit, "m²")

        total = sum(
            item.quantity * (CMCC if item.code == cmcc_code else PRICES[item.code])
            for item in items.values()
        )
        self.assertAlmostEqual(total, D("493899.74"), delta=D("0.05"))

        price = OwnItemPrice.objects.get(item=record.cmcc_item)
        self.assertEqual((price.value, price.source), (CMCC, "CUB/GO abr/26"))
        self.assertEqual(str(price.price_date), "2026-04-01")

        service = record.service
        self.assertEqual((service.code, service.unit, service.quantity), ("CAN", "un", D("1")))
        composition = service.compositions.get()
        self.assertEqual((composition.composition_id, composition.factor), (record.main.code, D("1")))
        self.assertEqual(response.data["composition"]["code"], record.main.code)

    def test_cp_informado_prevalece_sobre_a_extensao(self):
        saved = self.save(manual_segment_length_km="109.2", manual_cp="2.265").data
        self.assertEqual((saved["cp"], saved["cp_source"]), (D("2.2650"), "MANUAL"))
        self.assertEqual(self.create().status_code, 201)
        record = CanteiroComposition.objects.get(budget=self.budget)
        self.assertEqual(record.main.composition_items.get(code="M0066").quantity, D("0.5028300"))
        # Sem o Cp informado, volta a extensão / 100.
        cleared = self.save(manual_segment_length_km="109.2", manual_cp=None).data
        self.assertEqual((cleared["cp"], cleared["cp_source"]), (D("1.092"), "EXTENSION"))

    def test_criar_de_novo_atualiza(self):
        self.save()
        self.assertEqual(self.create().status_code, 201)
        record = CanteiroComposition.objects.get(budget=self.budget)
        self.save(cmcc="2100.00")
        again = self.create()
        self.assertEqual(again.status_code, 200, again.data)
        self.assertIn("atualizada", again.data["composition"]["messages"][0])
        self.assertEqual(CanteiroComposition.objects.get(budget=self.budget).main_id, record.main_id)
        self.assertEqual(OwnItemPrice.objects.get(item=record.cmcc_item).value, D("2100.00"))
        self.assertEqual(self.budget.services.filter(code="CAN").count(), 1)

    def test_entra_no_plano_independente(self):
        WorkPlan.objects.create(budget=self.budget, name="Plano 1", start_date="2026-05-01", end_date="2027-04-30")
        self.save()
        response = self.create()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(WorkPlanService.objects.filter(plan__budget=self.budget, service__code="CAN").exists())
        self.assertTrue(any("Plano 1" in message for message in response.data["composition"]["messages"]))

    def test_sem_dados_nao_cria(self):
        BudgetSchedule.objects.filter(budget=self.budget).delete()
        self.save(cmcc=None)
        response = self.create()
        self.assertEqual(response.status_code, 400)
        self.assertIn("prazo da obra", response.data["detail"])
        self.assertIn("CMCC", response.data["detail"])
        self.assertFalse(CanteiroComposition.objects.exists())

    def test_orcamento_finalizado(self):
        self.save()
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.create().status_code, 409)
