"""API de cotações de materiais (UC-08)."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, Project
from occurrences.models import Material, Supplier, SupplierLocation, SupplierLocationMaterial
from quotations.domain.adjustment import IndexSeries
from quotations.domain.sicro import SicroPrice, PricebookError, compare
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
            raise PricebookError(self.error)
        return {
            code: self.table[(code, uf, data_base)]
            for code in codes
            if (code, uf, data_base) in self.table
        }

    def latest(self, code):
        if self.error:
            raise PricebookError(self.error)
        rows = [p for p in self.table.values() if p.code == code]
        return max(rows, key=lambda p: p.data_base, default=None)


class FakeUnitMasses:
    """Massas por unidade e transportes do pricebook (buscar-massas-unitarias)."""

    def __init__(self, materials=None):
        self.table = dict(materials or {})
        self.error = None
        self.calls = []

    def materials(self, codes, *, data_base):
        self.calls.append((tuple(sorted(codes)), data_base))
        if self.error:
            raise PricebookError(self.error)
        return {code: self.table[code] for code in codes if code in self.table}


class FakeTransportEngine:
    """composition-engine falso: fatores de transporte e custo das composições."""

    def __init__(self, factors=None, prices=None):
        self.factors = dict(factors or {})
        self.prices = dict(prices or {})
        self.price_calls = []

    def transport_factors(self, *, composition_id, **_):
        return self.factors.get(composition_id, [])

    def calculate(self, *, composition_id, reference_base_date, **_):
        from app.ports.composition_calculator import CalculatedComposition

        self.price_calls.append((composition_id, reference_base_date))
        return CalculatedComposition(composition_id, reference_base_date, self.prices[composition_id])


def month(text):
    return date.fromisoformat(f"{text}-01")


IGP_DI = IndexSeries(id=6, name="IGP-DI", base_date=month("1994-08"), discontinued_after=None)
INCC = IndexSeries(id=7, name="INCC", base_date=month("1994-08"), discontinued_after=None)
RUBBER = IndexSeries(id=31, name="Asfalto Borracha", base_date=month("2018-12"), discontinued_after=None)
BINDERS = IndexSeries(
    id=19, name="Ligantes Betuminosos", base_date=month("2000-12"), discontinued_after=month("2023-12")
)
OLD_IGP_DI = IndexSeries(
    id=1, name="IGP-DI", base_date=month("1990-01"), discontinued_after=month("1994-07")
)


class FakeIndexes:
    """Índices falsos: I(07/2023) = 1000 e I(05/2024) = 1100 no IGP-DI."""

    def __init__(self):
        self.table = {
            IGP_DI.id: {month("2017-01"): Decimal("600"), month("2023-07"): Decimal("1000"),
                        month("2024-05"): Decimal("1100")},
            INCC.id: {month("2023-07"): Decimal("100"), month("2024-05"): Decimal("125")},
            RUBBER.id: {month("2023-07"): Decimal("150")},
            BINDERS.id: {month("2023-07"): Decimal("900"), month("2023-12"): Decimal("950")},
        }
        self.error = None
        self.value_calls = []

    def series(self):
        if self.error:
            raise PricebookError(self.error)
        return [OLD_IGP_DI, IGP_DI, INCC, RUBBER, BINDERS]

    def values(self, index_id, months):
        if self.error:
            raise PricebookError(self.error)
        self.value_calls.append((index_id, tuple(months)))
        return {m: v for m, v in self.table.get(index_id, {}).items() if m in months}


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
        self.indexes = FakeIndexes()
        patcher = patch("quotations.api.views.get_adjustment_indexes", return_value=self.indexes)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.masses = FakeUnitMasses()
        self.engine = FakeTransportEngine()
        for name, value in (
            ("get_unit_masses", self.masses),
            ("get_transport_adapter", self.engine),
            ("get_transport_cache", None),
        ):
            patcher = patch(f"quotations.delivery_service.{name}", return_value=value)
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
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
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
    def test_compara_o_preco_reajustado_com_o_sicro(self):
        # 99 em 05/2024 × 1000/1100 = 90 em 07/2023; 104,50 → 95.
        self.create(unit_price="99.00")
        self.create(material_code="M0191", unit_price="104.50")

        body = self.client.get(
            "/quotations", {"compare_uf": "df", "compare_data_base": "2023-07-01"}
        ).json()

        self.assertEqual(body["compare"], {"uf": "DF", "data_base": "2023-07-01"})
        self.assertIsNone(body["sicro_error"])
        self.assertIsNone(body["adjustment_error"])
        sand, gravel = body["results"]
        self.assertEqual(sand["adjustment_index"], {"id": 6, "name": "IGP-DI (08/1994 = 100)"})
        self.assertEqual(
            sand["adjustment"],
            {
                "index_id": 6, "index_name": "IGP-DI",
                "quotation_month": "2024-05-01", "target_month": "2023-07-01",
                "quotation_index": "1100", "target_index": "1000",
                "factor": "0.909091", "adjusted_unit_price": "90.0000", "error": None,
            },
        )
        self.assertEqual(sand["sicro"]["unit_price"], "80.00")
        self.assertEqual(sand["sicro"]["difference"], "10.0000")
        self.assertEqual(sand["sicro"]["difference_percent"], "12.50")
        self.assertEqual(gravel["adjustment"]["adjusted_unit_price"], "95.0000")
        self.assertEqual(gravel["sicro"]["difference_percent"], "-5.00")
        # Uma consulta de valores para a série usada, com os meses necessários.
        self.assertEqual(self.indexes.value_calls, [(6, (month("2023-07"), month("2024-05")))])
        # Uma consulta ao pricebook para a lista inteira.
        self.assertEqual(self.prices.calls, [(("M0028", "M0191"), "DF", "2023-07-01")])

    def test_outra_data_base_muda_o_reajuste_e_o_sicro(self):
        # 99 × 600/1100 = 54 em 01/2017; SICRO 60.
        self.create(unit_price="99.00")
        item = self.client.get(
            "/quotations", {"compare_uf": "DF", "compare_data_base": "2017-01-01"}
        ).json()["results"][0]
        self.assertEqual(item["adjustment"]["adjusted_unit_price"], "54.0000")
        self.assertEqual(item["sicro"]["difference_percent"], "-10.00")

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
        quotation_id = self.create(unit_price="99.00").json()["id"]

        response = self.client.post(self.url(), {"quotation_id": quotation_id, "notes": "menor preço"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)

        # A cotação muda depois? O orçamento guarda o preço da época.
        SupplierQuotation.objects.filter(pk=quotation_id).update(unit_price=Decimal("99"))

        body = self.client.get(self.url()).json()
        self.assertEqual(body["budget_status"], "DRAFT")
        self.assertEqual(body["compare"], {"uf": "DF", "data_base": "2023-07-01"})
        link = body["results"][0]
        self.assertEqual(link["unit_price"], "99.000000")
        self.assertEqual(link["adjustment_index"]["name"], "IGP-DI (08/1994 = 100)")
        self.assertEqual(link["adjustment"]["adjusted_unit_price"], "90.0000")
        self.assertEqual(link["supplier_name"], "Areal Lemos")
        self.assertEqual(link["material_description"], "Areia média")
        self.assertEqual(link["notes"], "menor preço")
        self.assertEqual(link["sicro"]["difference_percent"], "12.50")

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


class AdjustmentTests(QuotationAPITestBase):
    def compared(self, data_base="2023-07-01", **overrides):
        self.create(**overrides)
        return self.client.get(
            "/quotations", {"compare_uf": "DF", "compare_data_base": data_base}
        ).json()

    def test_serie_padrao_e_o_igp_di_em_vigor(self):
        body = self.create().json()
        self.assertEqual(body["adjustment_index"], {"id": 6, "name": "IGP-DI (08/1994 = 100)"})
        self.assertIsNone(body["adjustment"])

    def test_escolhe_outra_serie(self):
        item = self.compared(adjustment_index_id=INCC.id, unit_price="100")["results"][0]
        self.assertEqual(item["adjustment_index"]["id"], 7)
        # 100 × 100/125.
        self.assertEqual(item["adjustment"]["adjusted_unit_price"], "80.0000")
        self.assertEqual(item["sicro"]["difference_percent"], "0.00")

    def test_serie_inexistente_responde_400(self):
        response = self.create(adjustment_index_id=999)
        self.assertEqual(response.status_code, 400)
        self.assertIn("999", response.json()["adjustment_index_id"][0])

    def test_indices_fora_do_ar_no_cadastro_responde_502(self):
        self.indexes.error = "Não foi possível ler os índices"
        self.assertEqual(self.create().status_code, 502)

    def test_mes_da_base_vale_100(self):
        # Asfalto Borracha: dez/2018 = 100, sem valor gravado; 07/2023 = 150.
        item = self.compared(adjustment_index_id=RUBBER.id, quoted_at="2018-12-20", unit_price="60")["results"][0]
        self.assertEqual(item["adjustment"]["quotation_index"], "100")
        self.assertEqual(item["adjustment"]["adjusted_unit_price"], "90.0000")

    def test_mes_anterior_a_base_nao_reajusta(self):
        item = self.compared(adjustment_index_id=RUBBER.id, quoted_at="2018-06-10")["results"][0]
        self.assertIsNone(item["adjustment"]["adjusted_unit_price"])
        self.assertIn("anterior à base", item["adjustment"]["error"])
        # Sem reajuste, o SICRO aparece, mas sem diferença.
        self.assertEqual(item["sicro"]["unit_price"], "80.00")
        self.assertIsNone(item["sicro"]["difference"])

    def test_data_base_sem_indice_publicado(self):
        item = self.compared(data_base="2030-01-01")["results"][0]
        self.assertIn("ainda não publicado", item["adjustment"]["error"])

    def test_serie_descontinuada(self):
        item = self.compared(adjustment_index_id=BINDERS.id, data_base="2024-05-01")["results"][0]
        self.assertIn("descontinuada após 12/2023", item["adjustment"]["error"])

    def test_indices_fora_do_ar_na_lista(self):
        self.create()
        self.indexes.error = "Não foi possível ler os índices de reajustamento (HTTP 502)."
        body = self.client.get("/quotations", {"compare_uf": "DF", "compare_data_base": "2023-07-01"}).json()
        self.assertIn("índices", body["adjustment_error"])
        item = body["results"][0]
        self.assertIsNone(item["adjustment"])
        self.assertEqual(item["sicro"]["unit_price"], "80.00")
        self.assertIsNone(item["sicro"]["difference"])

    def test_troca_a_serie(self):
        quotation_id = self.create().json()["id"]
        response = self.client.patch(f"/quotations/{quotation_id}", {"adjustment_index_id": INCC.id}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["adjustment_index"]["id"], 7)

    def test_cotacao_em_uso_nao_troca_a_serie(self):
        quotation_id = self.create().json()["id"]
        self.client.post(f"/budgets/{self.budget.pk}/quotations", {"quotation_id": quotation_id}, format="json")
        response = self.client.patch(f"/quotations/{quotation_id}", {"adjustment_index_id": INCC.id}, format="json")
        self.assertEqual(response.status_code, 409)

    def test_pesquisa_do_orcamento_guarda_a_serie(self):
        quotation_id = self.create(adjustment_index_id=INCC.id, unit_price="100").json()["id"]
        self.client.post(f"/budgets/{self.budget.pk}/quotations", {"quotation_id": quotation_id}, format="json")
        link = BudgetQuotation.objects.get()
        self.assertEqual((link.adjustment_index_id_snapshot, link.adjustment_index_name_snapshot),
                         (7, "INCC (08/1994 = 100)"))


class UnitConversionTests(QuotationAPITestBase):
    """Conversão de unidades: a base é a unidade do SICRO; preço × fator × reajuste."""

    def compared(self, **overrides):
        self.create(**overrides)
        return self.client.get(
            "/quotations", {"compare_uf": "DF", "compare_data_base": "2023-07-01"}
        ).json()["results"][0]

    def test_sem_fator_nao_ha_conversao(self):
        body = self.create().json()
        self.assertIsNone(body["unit_conversion"])

    def test_converte_reajusta_e_compara_na_unidade_do_sicro(self):
        # 110 R$/t × 1,5 t/m³ = 165 R$/m³; × 1000/1100 = 150; SICRO 80.
        item = self.compared(unit="t", unit_price="110", unit_conversion_factor="1.5")
        self.assertEqual(item["unit_conversion"], {
            "factor": "1.500000",
            "from_unit": "t",
            "to_unit": "m³",
            "converted_unit_price": "165.0000",
        })
        self.assertEqual(item["adjustment"]["adjusted_unit_price"], "150.0000")
        self.assertTrue(item["sicro"]["comparable"])
        self.assertEqual(item["sicro"]["difference"], "70.0000")
        self.assertEqual(item["sicro"]["difference_percent"], "87.50")

    def test_unidade_diferente_sem_fator_nao_compara(self):
        item = self.compared(unit="t", unit_price="110")
        self.assertIsNone(item["unit_conversion"])
        self.assertFalse(item["sicro"]["comparable"])

    def test_fator_com_a_mesma_unidade_tambem_multiplica(self):
        # Ex.: perdas ou empolamento: 88 × 1,1 × 1000/1100 = 88.
        item = self.compared(unit_price="88", unit_conversion_factor="1.1")
        self.assertEqual(item["adjustment"]["adjusted_unit_price"], "88.0000")
        self.assertEqual(item["sicro"]["difference_percent"], "10.00")

    def test_fator_precisa_ser_positivo(self):
        response = self.create(unit_conversion_factor="0")
        self.assertEqual(response.status_code, 400)
        self.assertIn("unit_conversion_factor", response.json()["details"])

    def test_altera_e_remove_o_fator(self):
        quotation_id = self.create(unit="t").json()["id"]
        response = self.client.patch(
            f"/quotations/{quotation_id}", {"unit_conversion_factor": "1.5"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["unit_conversion"]["converted_unit_price"], "132.0000")
        response = self.client.patch(
            f"/quotations/{quotation_id}", {"unit_conversion_factor": None}, format="json"
        )
        self.assertIsNone(response.json()["unit_conversion"])

    def test_cotacao_em_uso_nao_muda_o_fator(self):
        quotation_id = self.create().json()["id"]
        self.client.post(f"/budgets/{self.budget.pk}/quotations", {"quotation_id": quotation_id}, format="json")
        response = self.client.patch(
            f"/quotations/{quotation_id}", {"unit_conversion_factor": "2"}, format="json"
        )
        self.assertEqual(response.status_code, 409)

    def test_pesquisa_do_orcamento_usa_o_fator_do_snapshot(self):
        quotation_id = self.create(unit="t", unit_price="110", unit_conversion_factor="1.5").json()["id"]
        self.client.post(f"/budgets/{self.budget.pk}/quotations", {"quotation_id": quotation_id}, format="json")
        self.assertEqual(BudgetQuotation.objects.get().unit_conversion_factor_snapshot, Decimal("1.5"))

        item = self.client.get(f"/budgets/{self.budget.pk}/quotations").json()["results"][0]
        self.assertEqual(item["unit_conversion"]["to_unit"], "m³")
        # Orçamento em 07/2023: 165 × 1000/1100 = 150; SICRO 80.
        self.assertEqual(item["adjustment"]["adjusted_unit_price"], "150.0000")
        self.assertEqual(item["sicro"]["difference_percent"], "87.50")

    def test_comparacao_convertida_ignora_a_unidade_cotada(self):
        result = compare(Decimal("120"), "t", sicro("M0191", "100.00", unit="m³"), converted=True)
        self.assertTrue(result.comparable)
        self.assertEqual(result.difference_percent, Decimal("20.00"))
