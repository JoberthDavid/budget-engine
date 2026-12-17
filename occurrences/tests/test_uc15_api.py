"""UC15: naturezas e materiais pelo código SICRO no cadastro de locais."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from occurrences.models import Material, MaterialNature, Supplier, SupplierLocation
from quotations.domain.sicro import PricebookError, SicroPrice


class FakeSicro:
    def __init__(self, known):
        self.known = known
        self.error = None

    def latest(self, code):
        if self.error:
            raise PricebookError(self.error)
        if code not in self.known:
            return None
        description, unit = self.known[code]
        return SicroPrice(code=code, description=description, unit=unit, unit_price=1, uf="DF", data_base="2025-01-01")


class UC15Tests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={
                "sub": "user:test",
                "scope": [
                    "occurrences:locations:read",
                    "occurrences:locations:create",
                    "occurrences:locations:update",
                ],
            },
        )
        self.supplier = Supplier.objects.create(legal_name="Pedreira Central Ltda")
        self.sicro = FakeSicro({"M0005": ("Brita 0", "m³"), "M0028": ("Areia média", "m³")})
        patcher = patch("occurrences.api.services.get_sicro_prices", return_value=self.sicro)
        patcher.start()
        self.addCleanup(patcher.stop)

    def payload(self, **extra):
        return {
            "supplier": self.supplier.pk,
            "name": "Pedreira Norte",
            "municipality": "Sobradinho",
            "state": "DF",
            "latitude": "-15.650000",
            "longitude": "-47.790000",
            **extra,
        }

    def test_naturezas_padrao_ativas(self):
        response = self.client.get("/occurrences/natures")

        self.assertEqual(response.status_code, 200)
        codes = {nature["code"] for nature in response.json()}
        self.assertTrue({"pedreira", "areal", "jazida", "usina-asfaltica", "canteiro"} <= codes)

        MaterialNature.objects.filter(code="canteiro").update(active=False)
        codes = {nature["code"] for nature in self.client.get("/occurrences/natures").json()}
        self.assertNotIn("canteiro", codes)

    def test_naturezas_pedem_escopo_de_leitura(self):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:x"),
            token={"sub": "user:x", "scope": ["occurrences:suppliers:read"]},
        )
        self.assertEqual(self.client.get("/occurrences/natures").status_code, 403)

    def test_cria_local_com_natureza_e_materiais_pelo_codigo_sicro(self):
        pedreira = MaterialNature.objects.get(code="pedreira")

        response = self.client.post(
            "/occurrences/locations",
            self.payload(nature_ids=[pedreira.pk], material_codes=["m0005", " M0028 "]),
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual([m["code"] for m in body["materials"]], ["M0005", "M0028"])
        self.assertEqual(body["materials"][0]["description"], "Brita 0")
        self.assertEqual([n["code"] for n in body["natures"]], ["pedreira"])
        self.assertEqual(body["latitude"], "-15.650000")

    def test_atualizar_materiais_pelo_codigo_desativa_os_que_sairam(self):
        created = self.client.post(
            "/occurrences/locations", self.payload(material_codes=["M0005", "M0028"]), format="json"
        ).json()

        response = self.client.patch(
            f"/occurrences/locations/{created['id']}", {"material_codes": ["M0028"]}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.content)
        states = {m["code"]: m["active"] for m in response.json()["materials"]}
        self.assertEqual(states, {"M0005": False, "M0028": True})

    def test_codigo_fora_do_sicro_nao_grava_nada(self):
        response = self.client.post(
            "/occurrences/locations", self.payload(material_codes=["M0005", "X999"]), format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"material_codes": ["Material X999 não encontrado no SICRO."]})
        self.assertFalse(SupplierLocation.objects.filter(name="Pedreira Norte").exists())
        self.assertFalse(Material.objects.filter(code="M0005").exists())

    def test_codigos_repetidos_ou_vazios(self):
        for codes in (["M0005", "m0005"], [" "]):
            response = self.client.post("/occurrences/locations", self.payload(material_codes=codes), format="json")
            self.assertEqual(response.status_code, 400)
            self.assertIn("material_codes", response.json()["details"])

    def test_falha_do_pricebook_vira_502(self):
        self.sicro.error = "pricebook fora do ar"

        response = self.client.post("/occurrences/locations", self.payload(material_codes=["M0005"]), format="json")

        self.assertEqual(response.status_code, 502)
        self.assertFalse(SupplierLocation.objects.filter(name="Pedreira Norte").exists())
