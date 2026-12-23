"""Vínculo dos materiais asfálticos do SICRO com os produtos da ANP, por orçamento."""

from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase

from anp.adapters import AnpProduct, PricebookAnpAdapter, SicroOption
from anp.models import BudgetAnpMaterial
from quotations.domain.sicro import PricebookError
from quotations.test_api import QuotationAPITestBase


class FakeAnp:
    def __init__(self):
        self.error = None
        self.options = [
            SicroOption("M0104", "Cimento asfáltico CAP 50/70", "t", 1, "CAP 50/70"),
            SicroOption("M1946", "Emulsão asfáltica RR-1C", "t", 2, "EMULSÃO RR-1C"),
        ]
        self.product_list = [AnpProduct(1, "CAP 50/70"), AnpProduct(2, "EMULSÃO RR-1C"), AnpProduct(3, "CAP 30/45")]

    def sicro_materials(self):
        if self.error:
            raise PricebookError(self.error)
        return list(self.options)

    def products(self):
        if self.error:
            raise PricebookError(self.error)
        return list(self.product_list)


class AnpAPITests(QuotationAPITestBase):
    def setUp(self):
        super().setUp()
        self.source = FakeAnp()
        patcher = patch("anp.application.get_anp_source", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    def url(self):
        return f"/budgets/{self.budget.pk}/anp-materials"

    def put(self, materials):
        return self.client.put(self.url(), {"materials": materials}, format="json")

    def test_lista_sem_vinculo_com_a_sugestao_do_pricebook(self):
        body = self.client.get(self.url()).json()
        self.assertEqual([row["sicro_code"] for row in body["materials"]], ["M0104", "M1946"])
        first = body["materials"][0]
        self.assertIsNone(first["anp_product_id"])
        self.assertEqual((first["suggested_product_id"], first["suggested_product_name"]), (1, "CAP 50/70"))
        self.assertEqual([item["name"] for item in body["anp_products"]], ["CAP 50/70", "EMULSÃO RR-1C", "CAP 30/45"])
        self.assertTrue(any("Nenhum material" in message for message in body["messages"]))

    def test_grava_substitui_e_desfaz(self):
        response = self.put([{"sicro_code": "m0104", "anp_product_id": 3}, {"sicro_code": "M1946", "anp_product_id": 2}])
        self.assertEqual(response.status_code, 200, response.content)
        rows = {row["sicro_code"]: row for row in response.json()["materials"]}
        self.assertEqual((rows["M0104"]["anp_product_id"], rows["M0104"]["anp_product_name"]), (3, "CAP 30/45"))
        link = BudgetAnpMaterial.objects.get(budget=self.budget, sicro_code="M0104")
        self.assertEqual((link.sicro_description, link.sicro_unit, link.anp_product_name),
                         ("Cimento asfáltico CAP 50/70", "t", "CAP 30/45"))

        # O material fora da lista, ou com produto null, fica sem vínculo.
        response = self.put([{"sicro_code": "M0104", "anp_product_id": None}])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(BudgetAnpMaterial.objects.filter(budget=self.budget).exists())

    def test_vinculo_de_material_que_saiu_do_pricebook_continua(self):
        self.put([{"sicro_code": "M0104", "anp_product_id": 1}])
        self.source.options = self.source.options[1:]
        body = self.client.get(self.url()).json()
        self.assertEqual(body["materials"][0]["sicro_code"], "M0104")
        self.assertEqual(body["materials"][0]["anp_product_id"], 1)
        # E pode ser regravado.
        self.assertEqual(self.put([{"sicro_code": "M0104", "anp_product_id": 3}]).status_code, 200)

    def test_validacoes(self):
        self.assertEqual(self.put([{"sicro_code": "M9999", "anp_product_id": 1}]).status_code, 400)
        self.assertEqual(self.put([{"sicro_code": "M0104", "anp_product_id": 99}]).status_code, 400)
        self.assertEqual(self.put([{"sicro_code": "M0104", "anp_product_id": 1},
                                   {"sicro_code": "M0104", "anp_product_id": 2}]).status_code, 400)
        self.assertEqual(self.client.put(self.url(), {}, format="json").status_code, 400)
        self.source.error = "fora do ar"
        self.assertEqual(self.put([{"sicro_code": "M0104", "anp_product_id": 1}]).status_code, 502)
        body = self.client.get(self.url()).json()
        self.assertIn("fora do ar", body["messages"])

    def test_finalizado_e_escopo(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.put([]).status_code, 403)
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        self.budget.status = "FINALIZED"
        self.budget.save(update_fields=["status"])
        self.assertEqual(self.put([]).status_code, 409)


class AnpAdapterTests(SimpleTestCase):
    def test_produtos_e_materiais(self):
        from anp.adapters import MATERIALS_PATH, PRODUCTS_PATH

        adapter = PricebookAnpAdapter(base_url="http://x", token="t")
        rows = {
            PRODUCTS_PATH: [{"id": 2, "name": "EMULSÃO", "discontinued_after": None},
                            {"id": 1, "name": "CAP 50/70", "discontinued_after": "2024-01-01"}],
            MATERIALS_PATH: [{"sicro_code": "m0104", "sicro_description": "CAP", "sicro_unit": "t", "product": 1,
                              "anp_product": "CAP 50/70"}],
        }
        with patch.object(PricebookAnpAdapter, "_rows", side_effect=lambda path, params: rows[path]):
            self.assertEqual(adapter.products(), [AnpProduct(1, "CAP 50/70", date(2024, 1, 1)), AnpProduct(2, "EMULSÃO")])
            self.assertEqual(adapter.sicro_materials(), [SicroOption("M0104", "CAP", "t", 1, "CAP 50/70")])
        with patch.object(PricebookAnpAdapter, "_rows", return_value=[{"name": "x"}]):
            with self.assertRaises(PricebookError):
                adapter.products()
