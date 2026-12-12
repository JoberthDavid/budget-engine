"""API de cotações de materiais (UC-08)."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, Project
from occurrences.models import Material, Supplier, SupplierLocation, SupplierLocationMaterial
from quotations.domain.sicro import SicroPrice, SicroPriceError, compare
from quotations.models import BudgetQuotation, SupplierQuotation

ALL_SCOPES = (
    "quotations:quotations:read",
    "quotations:quotations:create",
    "quotations:quotations:update",
    "quotations:quotations:delete",
    "budgets:budgets:read",
    "budgets:budgets:update",
)


def sicro(code, price, unit="m³", uf="DF", data_base="2023-07-01", description=None):
    return SicroPrice(
        code=code, description=description or f"Material {code}", unit=unit,
        unit_price=Decimal(price), uf=uf, data_base=data_base,
    )


class FakePrices:
    """Pricebook falso: preços por (código, UF, data-base)."""

    def __init__(self, prices):
        self.table = {(p.code, p.uf, p.data_base): p for p in prices}
        self.error = None
        self.calls = []

    def prices(self, codes, *, uf, data_base):
        self.calls.append((tuple(sorted(set(codes))), uf, data_base))
        if self.error:
            raise SicroPriceError(self.error)
        return {
            code: self.table[(code, uf, data_base)]
            for code in codes
            if (code, uf, data_base) in self.table
        }

    def latest(self, code):
        if self.error:
            raise SicroPriceError(self.error)
        rows = [p for p in self.table.values() if p.code == code]
        return max(rows, key=lambda p: p.data_base, default=None)


class QuotationAPITestBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate(*ALL_SCOPES)

        supplier = Supplier.objects.create(legal_name="Areal Lemos Ltda.", trade_name="Areal Lemos")
        self.location = SupplierLocation.objects.create(
            supplier=supplier, name="Porto de areia", municipality="Goiânia", state="GO",
        )
        other = Supplier.objects.create(legal_name="Pedreira Ciplan S.A.")
        self.other_location = SupplierLocation.objects.create(
            supplier=other, name="Pedreira", municipality="Sobradinho", state="DF",
        )

        self.prices = FakePrices([
            sicro("M0028", "80.00", description="Areia média"),
            sicro("M0028", "60.00", data_base="2017-01-01", description="Areia média (2017)"),
            sicro("M0191", "100.00", unit="m³", description="Brita 1"),
            sicro("M0798", "86.93", unit="dm³", description="Apoio de neoprene"),
        ])
        patcher = patch("quotations.api.views.get_sicro_prices", return_value=self.prices)
        patcher.start()
        self.addCleanup(patcher.stop)

        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="df", methodology="SC",
            type_system="ON", monetary_base_date="2023-07-01",
        )

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes)},
        )

    def create(self, **overrides):
        body = {
            "supplier_location_id": self.location.pk,
            "material_code": "M0028",
            "quoted_at": "2024-05-10",
            "valid_until": "2099-12-31",
            "unit_price": "88.00",
            "source_document": "Proposta 12/2024",
            **overrides,
        }
        return self.client.post("/quotations", body, format="json")


class QuotationCrudTests(QuotationAPITestBase):
    def test_cadastra_com_material_do_sicro(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()

        self.assertEqual(body["material"]["code"], "M0028")
        # Descrição e unidade da data-base mais recente do pricebook.
        self.assertEqual(body["material"]["description"], "Areia média")
        self.assertEqual(body["unit"], "m³")
        self.assertEqual(body["status"], "VALID")
        self.assertEqual(body["supplier"]["name"], "Areal Lemos")
        self.assertEqual(body["supplier_location"]["state"], "GO")
        self.assertFalse(body["in_use"])

        material = Material.objects.get(code="M0028")
        self.assertTrue(
            SupplierLocationMaterial.objects.filter(
                supplier_location=self.location, material=material, active=True
            ).exists()
        )

    def test_reativa_a_oferta_e_atualiza_a_copia_do_material(self):
        material = Material.objects.create(code="M0028", description="velha", unit="t")
        SupplierLocationMaterial.objects.create(supplier_location=self.location, material=material, active=False)

        self.assertEqual(self.create(unit="t").status_code, 201)

        material.refresh_from_db()
        self.assertEqual((material.description, material.unit), ("Areia média", "m³"))
        self.assertTrue(SupplierLocationMaterial.objects.get(material=material).active)

    def test_material_fora_do_sicro_responde_400(self):
        response = self.create(material_code="X999")
        self.assertEqual(response.status_code, 400)
        self.assertIn("não encontrado no SICRO", response.json()["material_code"][0])
        self.assertFalse(SupplierQuotation.objects.exists())

    def test_pricebook_fora_do_ar_responde_502(self):
        self.prices.error = "Preços SICRO indisponíveis"
        self.assertEqual(self.create().status_code, 502)

    def test_validade_antes_da_cotacao_responde_400(self):
        response = self.create(valid_until="2024-01-01")
        self.assertEqual(response.status_code, 400)
        self.assertIn("valid_until", response.json())

    def test_local_inexistente_responde_400(self):
        self.assertEqual(self.create(supplier_location_id=9999).status_code, 400)

    def test_lista_com_filtros_e_busca(self):
        self.create()
        self.create(material_code="M0191", unit_price="95", supplier_location_id=self.other_location.pk)

        codes = lambda response: [item["material"]["code"] for item in response.json()["results"]]  # noqa: E731

        self.assertEqual(codes(self.client.get("/quotations")), ["M0028", "M0191"])
        self.assertEqual(codes(self.client.get("/quotations", {"material_code": "M0191"})), ["M0191"])
        self.assertEqual(codes(self.client.get("/quotations", {"search": "ciplan"})), ["M0191"])
        self.assertEqual(codes(self.client.get("/quotations", {"search": "areia"})), ["M0028"])
        self.assertEqual(
            codes(self.client.get("/quotations", {"supplier_location_id": self.location.pk})), ["M0028"]
        )
        self.assertIsNone(self.client.get("/quotations").json()["compare"])

    def test_invalida_e_exclui(self):
        quotation_id = self.create().json()["id"]

        response = self.client.patch(f"/quotations/{quotation_id}", {"status": "CANCELLED"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "CANCELLED")

        response = self.client.delete(f"/quotations/{quotation_id}")
        self.assertEqual(response.status_code, 204)
        self.assertFalse(SupplierQuotation.objects.exists())

    def test_cotacao_vencida_e_sinalizada(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        body = self.create(quoted_at="2024-01-01", valid_until=yesterday).json()
        self.assertTrue(body["is_expired"])

    def test_escopos(self):
        self.authenticate("quotations:quotations:read")
        self.assertEqual(self.client.get("/quotations").status_code, 200)
        self.assertEqual(self.create().status_code, 403)


class SicroComparisonTests(QuotationAPITestBase):
    def test_compara_na_uf_e_data_base_pedidas(self):
        self.create(unit_price="88.00")
        self.create(material_code="M0191", unit_price="95.00")

        body = self.client.get(
            "/quotations", {"compare_uf": "df", "compare_data_base": "2023-07-01"}
        ).json()

        self.assertEqual(body["compare"], {"uf": "DF", "data_base": "2023-07-01"})
        self.assertIsNone(body["sicro_error"])
        sand, gravel = body["results"]
        self.assertEqual(sand["sicro"]["unit_price"], "80.00")
        self.assertEqual(sand["sicro"]["difference"], "8.0000")
        self.assertEqual(sand["sicro"]["difference_percent"], "10.00")
        self.assertEqual(gravel["sicro"]["difference_percent"], "-5.00")
        # Uma consulta ao pricebook para a lista inteira.
        self.assertEqual(self.prices.calls, [(("M0028", "M0191"), "DF", "2023-07-01")])

    def test_outra_data_base_muda_o_preco(self):
        self.create(unit_price="66.00")
        body = self.client.get(
            "/quotations", {"compare_uf": "DF", "compare_data_base": "2017-01-01"}
        ).json()
        self.assertEqual(body["results"][0]["sicro"]["difference_percent"], "10.00")

    def test_unidade_diferente_nao_e_comparavel(self):
        self.create(unit="t")
        item = self.client.get(
            "/quotations", {"compare_uf": "DF", "compare_data_base": "2023-07-01"}
        ).json()["results"][0]
        self.assertFalse(item["sicro"]["comparable"])
        self.assertEqual(item["sicro"]["unit"], "m³")
        self.assertIsNone(item["sicro"]["difference"])

    def test_sem_preco_na_uf_vem_sem_sicro(self):
        self.create()
        item = self.client.get(
            "/quotations", {"compare_uf": "GO", "compare_data_base": "2023-07-01"}
        ).json()["results"][0]
        self.assertIsNone(item["sicro"])

    def test_pricebook_fora_do_ar_mantem_a_lista(self):
        self.create()
        self.prices.error = "Preços SICRO indisponíveis (HTTP 502)."
        body = self.client.get(
            "/quotations", {"compare_uf": "DF", "compare_data_base": "2023-07-01"}
        ).json()
        self.assertEqual(len(body["results"]), 1)
        self.assertIsNone(body["results"][0]["sicro"])
        self.assertIn("indisponíveis", body["sicro_error"])

    def test_data_base_invalida_responde_400(self):
        response = self.client.get("/quotations", {"compare_uf": "DF", "compare_data_base": "07/2023"})
        self.assertEqual(response.status_code, 400)

    def test_unidades_equivalentes(self):
        result = compare(Decimal("110"), "m3", sicro("M0191", "100.00", unit="m³"))
        self.assertTrue(result.comparable)
        self.assertEqual(result.difference_percent, Decimal("10.00"))


class BudgetQuotationTests(QuotationAPITestBase):
    def url(self, link_id=None):
        base = f"/budgets/{self.budget.pk}/quotations"
        return f"{base}/{link_id}" if link_id else base

    def test_usa_a_cotacao_no_orcamento_com_snapshot_e_comparacao(self):
        quotation_id = self.create(unit_price="88.00").json()["id"]

        response = self.client.post(self.url(), {"quotation_id": quotation_id, "notes": "menor preço"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)

        # A cotação muda depois? O orçamento guarda o preço da época.
        SupplierQuotation.objects.filter(pk=quotation_id).update(unit_price=Decimal("99"))

        body = self.client.get(self.url()).json()
        self.assertEqual(body["budget_status"], "DRAFT")
        self.assertEqual(body["compare"], {"uf": "DF", "data_base": "2023-07-01"})
        link = body["results"][0]
        self.assertEqual(link["unit_price"], "88.000000")
        self.assertEqual(link["supplier_name"], "Areal Lemos")
        self.assertEqual(link["material_description"], "Areia média")
        self.assertEqual(link["notes"], "menor preço")
        self.assertEqual(link["sicro"]["difference_percent"], "10.00")

    def test_cotacao_em_uso_so_muda_observacoes_e_nao_e_excluida(self):
        quotation_id = self.create().json()["id"]
        self.client.post(self.url(), {"quotation_id": quotation_id}, format="json")

        self.assertTrue(self.client.get(f"/quotations/{quotation_id}").json()["in_use"])
        self.assertEqual(
            self.client.patch(f"/quotations/{quotation_id}", {"unit_price": "1"}, format="json").status_code, 409
        )
        self.assertEqual(
            self.client.patch(f"/quotations/{quotation_id}", {"notes": "ok"}, format="json").status_code, 200
        )
        self.assertEqual(self.client.delete(f"/quotations/{quotation_id}").status_code, 409)

    def test_so_cotacao_valida_entra_no_orcamento(self):
        quotation_id = self.create(status="DRAFT").json()["id"]
        response = self.client.post(self.url(), {"quotation_id": quotation_id}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("válidas", str(response.json()))

    def test_mesma_cotacao_duas_vezes_responde_409(self):
        quotation_id = self.create().json()["id"]
        self.client.post(self.url(), {"quotation_id": quotation_id}, format="json")
        response = self.client.post(self.url(), {"quotation_id": quotation_id}, format="json")
        self.assertEqual(response.status_code, 409)

    def test_remove_da_pesquisa(self):
        quotation_id = self.create().json()["id"]
        link_id = self.client.post(self.url(), {"quotation_id": quotation_id}, format="json").json()["id"]

        self.assertEqual(self.client.delete(self.url(link_id)).status_code, 204)
        self.assertFalse(BudgetQuotation.objects.exists())
        # Fora do orçamento, a cotação volta a ser editável.
        self.assertFalse(self.client.get(f"/quotations/{quotation_id}").json()["in_use"])

    def test_orcamento_finalizado_nao_muda(self):
        quotation_id = self.create().json()["id"]
        link_id = self.client.post(self.url(), {"quotation_id": quotation_id}, format="json").json()["id"]
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)

        self.assertEqual(self.client.post(self.url(), {"quotation_id": quotation_id}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(self.url(link_id)).status_code, 409)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_excluir_rascunho_apaga_a_pesquisa(self):
        quotation_id = self.create().json()["id"]
        self.client.post(self.url(), {"quotation_id": quotation_id}, format="json")
        self.authenticate(*ALL_SCOPES, "budgets:budgets:delete")

        self.assertEqual(self.client.delete(f"/budgets/{self.budget.pk}").status_code, 204)
        self.assertFalse(BudgetQuotation.objects.exists())
        self.assertTrue(SupplierQuotation.objects.filter(pk=quotation_id).exists())

    def test_vincular_exige_escopo_de_alterar_orcamento(self):
        quotation_id = self.create().json()["id"]
        self.authenticate("budgets:budgets:read", "quotations:quotations:read")
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.post(self.url(), {"quotation_id": quotation_id}, format="json").status_code, 403)
