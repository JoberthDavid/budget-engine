"""UC-11: materiais asfálticos, preço posto na obra por origem."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase

from asphalt.domain import (
    AnpPrice,
    Material,
    Origin,
    OriginRecord,
    Product,
    adopt,
    origin_result,
    portaria_origin_error,
    product_family,
)
from asphalt.models import AsphaltBudgetConfig, AsphaltOriginRoute
from bdi.models import BDI, BDIMethod, BDIQuota, BudgetBDI
from quotations.domain.adjustment import IndexSeries
from quotations.domain.sicro import PricebookError
from quotations.test_api import FakeIndexes, QuotationAPITestBase, month

D = Decimal
CAP = Material("M0104", "Cimento asfáltico CAP 50/70", "t")
EMULSION = Material("M1946", "Emulsão asfáltica RR-1C", "t")
# Produtos da ANP (id do pricebook-engine).
CAP_ANP, EMULSION_ANP = 1, 2


def km(ln="0", rp="0", pv="0", fo="0"):
    return {"LN": D(ln), "RP": D(rp), "PV": D(pv), "FO": D(fo)}


def origin(id=1, uf="MG", codes=(), toll="0", **distances):
    return Origin(id, f"Origem {id}", "Betim", uf, tuple(codes), km(**distances), toll=D(toll))


def calc(item=None, **overrides):
    args = {
        "origin": item or origin(rp="10", pv="100"),
        "icms": D("17"),
        "anp": AnpPrice(date(2023, 5, 1), D("3000"), "MG"),
        "adjustment": (D("1.1"), None),
        "target": date(2023, 7, 1),
        "bdi_factor": D("1.15"),
        "pis": D("1.65"),
        "cofins": D("7.6"),
        "freight_adjustment": (D("1.5"), None),
    }
    args.update(overrides)
    return origin_result(**args)


class AsphaltDomainTests(SimpleTestCase):
    """Portaria DNIT 1977/2017: aquisição (art. 2º) e transporte (art. 3º)."""

    def test_aquisicao_com_icms_pis_cofins_e_bdi(self):
        result = calc()
        self.assertEqual(result.adjusted_price, D("3300.0000"))
        self.assertEqual(result.tax_rate, D("26.25"))
        # 3300 ÷ (1 − 0,2625) = 4474,5763; × 1,15.
        self.assertEqual(result.acquisition_price, D("4474.5763"))
        self.assertEqual(result.price_with_taxes, D("5145.7627"))

    def test_frete_pela_equacao_tarifaria_reajustada(self):
        result = calc(origin(ln="5", rp="10", pv="100", toll="3.5"))
        # 26,939 + 0,253 × 100 + 0,299 × 10 + 0,412 × 5 = 57,289 (07/2014).
        self.assertEqual(result.freight_base, D("57.2890"))
        self.assertEqual([(line.via, line.coefficient, line.cost) for line in result.freight_lines],
                         [("PV", D("0.253"), D("25.3000")), ("RP", D("0.299"), D("2.9900")),
                          ("LN", D("0.412"), D("2.0600"))])
        # × 1,5 (Pavimentação) + pedágio 3,50 = 89,4335; ÷ (1 − 0,17) = 107,7512; × 1,15.
        self.assertEqual(result.freight, D("89.4335"))
        self.assertEqual(result.freight_price, D("107.7512"))
        self.assertEqual(result.freight_with_taxes, D("123.9139"))
        self.assertEqual(result.delivered_price, D("5269.6766"))
        self.assertIsNone(result.error)

    def test_parcela_fixa_uma_vez(self):
        self.assertEqual(calc(origin(pv="0.0001")).freight_base, D("26.9390"))

    def test_mensagens(self):
        self.assertIn("ANP não tem preço", calc(anp=None).error)
        self.assertEqual(calc(adjustment=(None, "CAP: índice de 07/2023 ainda não publicado.")).error,
                         "CAP: índice de 07/2023 ainda não publicado.")
        no_icms = calc(icms=None)
        self.assertIsNone(no_icms.price_with_taxes)
        self.assertIn("ICMS de MG", no_icms.error)
        self.assertIn("BDI", calc(bdi_factor=None).error)
        self.assertIn("ferrovia", calc(origin(pv="10", fo="5")).error)
        self.assertEqual(calc(freight_adjustment=(None, "Pavimentação sem 07/2014")).error,
                         "Pavimentação sem 07/2014")
        without_km = calc(origin())
        self.assertEqual(without_km.price_with_taxes, D("5145.7627"))
        self.assertIsNone(without_km.delivered_price)
        self.assertIn("Sem distância", without_km.error)

    def test_adota_a_menor_entre_as_que_servem_e_tem_distancia(self):
        far = calc(origin(1, pv="500"))
        near = calc(origin(2, pv="30"))
        without_km = calc(origin(3))
        ineligible = calc(origin(4, pv="1"), origin_error="art. 4º")
        adopt([far, near, without_km, ineligible])
        self.assertEqual([far.adopted, near.adopted, without_km.adopted, ineligible.adopted],
                         [False, True, False, False])
        self.assertEqual((ineligible.eligible, ineligible.error), (False, "art. 4º"))

    def test_familia_do_produto(self):
        self.assertEqual(product_family("CAP 50/70"), "CAP")
        self.assertEqual(product_family("Asfalto Diluído CM-30"), "ADP")
        self.assertEqual(product_family("CM-30"), "ADP")
        self.assertEqual(product_family("Emulsão asfáltica RR-1C"), "EMULSAO")
        self.assertEqual(product_family("Asfalto borracha"), "CAP")

    def test_origens_do_art_4(self):
        def record(kind, municipality="Betim", uf="MG"):
            return Origin(1, "O", municipality, uf, (), {}, kind=kind)

        cap, emulsion = Product(1, "CAP 50/70"), Product(2, "EMULSÃO RR-1C")
        self.assertIsNone(portaria_origin_error(record("refinaria"), cap))
        self.assertIsNone(portaria_origin_error(record(""), emulsion))
        self.assertIsNone(portaria_origin_error(record("distribuidora", "Goiânia", "GO"), cap))
        self.assertIn("não é capital", portaria_origin_error(record("distribuidora", "Senador Canedo", "GO"), cap))
        self.assertIn("industrialização", portaria_origin_error(record("refinaria"), emulsion))
        self.assertIsNone(portaria_origin_error(record("distribuidora"), emulsion))

    def test_hipoteses_de_icms(self):
        from asphalt.domain import IcmsChoice, icms_choice

        graph = {("SP", "GO"): D("7"), ("GO", "GO"): D("19"), ("SP", "SP"): D("18")}
        self.assertEqual(icms_choice("OBRA", "SP", "GO", graph), IcmsChoice(D("19"), "SP → GO + DIFAL", D("7"), D("12")))
        self.assertEqual(icms_choice("OBRA", "GO", "GO", graph), IcmsChoice(D("19"), "GO → GO"))
        self.assertEqual(icms_choice("USINA", "SP", "GO", graph), IcmsChoice(D("7"), "SP → GO"))
        self.assertEqual(icms_choice("ORIGEM", "SP", "GO", graph), IcmsChoice(D("18"), "SP → SP"))
        # Sem a interestadual, a obra ainda tem a interna do destino, sem o DIFAL.
        self.assertEqual(icms_choice("OBRA", "MG", "GO", graph), IcmsChoice(D("19"), "MG → GO + DIFAL", None, None))
        self.assertIsNone(icms_choice("USINA", "MG", "GO", graph).rate)

    def test_origem_fornece_so_os_materiais_listados(self):
        self.assertTrue(origin(codes=()).supplies("M0104"))
        self.assertFalse(origin(codes=("M1946",)).supplies("M0104"))


REFINERY = OriginRecord(1, "REGAP", "Betim", "MG", (), True)
DISTRIBUTOR = OriginRecord(2, "Distribuidora", "Senador Canedo", "GO", ("M0104", "M1946"), True)
INACTIVE = OriginRecord(3, "Inativa", "Paulínia", "SP", (), False)


class FakeAsphalt:
    def __init__(self):
        self.origins_table = [REFINERY, DISTRIBUTOR, INACTIVE]
        self.icms_table = {"MG": D("18"), "GO": D("17"), "SP": None}
        self.icms_edges = {}
        self.prices_table = {
            "MG": {CAP_ANP: AnpPrice(month("2023-05"), D("3000"), "MG")},
            "GO": {
                CAP_ANP: AnpPrice(month("2023-07"), D("3200"), "GO"),
                EMULSION_ANP: AnpPrice(month("2023-07"), D("2500"), "GO"),
            },
        }
        self.error = None
        self.price_calls = []

    def origins(self):
        if self.error:
            raise PricebookError(self.error)
        return list(self.origins_table)

    def icms_graph(self):
        """Grafo do ICMS: a diagonal vem da tabela por UF; as demais arestas, de icms_edges."""
        return {**{(uf, uf): rate for uf, rate in self.icms_table.items()}, **self.icms_edges}

    def prices(self, uf, target):
        self.price_calls.append((uf, target))
        return dict(self.prices_table.get(uf, {}))


SERIES_CAP = IndexSeries(21, "Cimento Asfáltico de Petróleo (CAP)", month("2000-01"), None)
SERIES_EMULSION = IndexSeries(22, "Emulsão Asfáltica", month("2000-01"), None)
PAVING = IndexSeries(3, "Pavimentação", month("2000-01"), None)
# Base mais recente, mas sem 07/2014: não serve para o transporte.
NEW_PAVING = IndexSeries(13, "Pavimentação", month("2015-01"), None)


class AsphaltIndexes(FakeIndexes):
    """Índices setoriais do DNIT: CAP 800 → 1000 (05 → 07/2023), emulsão
    estável, Pavimentação 200 (07/2014) → 300 (07/2023)."""

    def __init__(self):
        super().__init__()
        self.table[SERIES_CAP.id] = {month("2023-05"): D("800"), month("2023-07"): D("1000")}
        self.table[SERIES_EMULSION.id] = {month("2023-07"): D("500")}
        self.table[PAVING.id] = {month("2014-07"): D("200"), month("2023-07"): D("300")}
        self.table[NEW_PAVING.id] = {month("2023-07"): D("150")}

    def series(self):
        return [*super().series(), SERIES_CAP, SERIES_EMULSION, NEW_PAVING, PAVING]


def link(budget, code="M0104", product=CAP_ANP, name="CAP 50/70", description=None, unit="t"):
    from anp.models import BudgetAnpMaterial

    descriptions = {"M0104": CAP.description, "M1946": EMULSION.description}
    return BudgetAnpMaterial.objects.create(
        budget=budget, sicro_code=code, sicro_description=description or descriptions.get(code, code),
        sicro_unit=unit, anp_product_id=product, anp_product_name=name,
    )


class AsphaltBase(QuotationAPITestBase):
    """Pricebook falso com refinaria, distribuidora, ANP, ICMS e BDI."""

    def setUp(self):
        super().setUp()
        self.asphalt = FakeAsphalt()
        self.asphalt_indexes = AsphaltIndexes()
        # Os cálculos abaixo usam a interna da UF da origem (editais do DNIT).
        from asphalt.models import AsphaltBudgetConfig

        AsphaltBudgetConfig.objects.update_or_create(budget=self.budget, defaults={"icms_regime": "ORIGEM"})
        for name, value in (("get_asphalt_prices", self.asphalt), ("get_adjustment_indexes", self.asphalt_indexes)):
            patcher = patch(f"asphalt.application.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Vínculo do usuário: material do SICRO → produto da ANP.
        link(self.budget, "M0104", CAP_ANP, "CAP 50/70")
        link(self.budget, "M1946", EMULSION_ANP, "EMULSÃO RR-1C")

        bdi = BDI.objects.create(name="BDI materiais", slug="bdi-materiais",
                                 method=BDIMethod.objects.create(method="SICRO"))
        BDIQuota.objects.create(bdi=bdi, group="A", description="LUCRO", percentage=D("15"),
                                variable="L", base="CD")
        self.link = BudgetBDI.objects.create(budget=self.budget, bdi=bdi)

        self.refinery, self.distributor = REFINERY, DISTRIBUTOR

    def url(self, suffix=""):
        return f"/budgets/{self.budget.pk}/asphalt-materials{suffix}"

    def configure(self):
        response = self.client.patch(self.url(), {"budget_bdi_id": self.link.pk}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        response = self.client.put(self.url("/routes"), {"routes": [
            {"origin_id": self.refinery.id, "km_pv": "500"},
            {"origin_id": self.distributor.id, "km_pv": "30"},
        ]}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class AsphaltAPITests(AsphaltBase):
    def test_sem_bdi_e_sem_km_pede_o_que_falta(self):
        body = self.client.get(self.url()).json()
        self.assertIsNone(body["config"]["budget_bdi_id"])
        self.assertEqual(body["budget_bdis"], [{"id": self.link.pk, "name": "BDI materiais"}])
        self.assertTrue(any("BDI" in message for message in body["messages"]))
        # Só as origens ativas.
        self.assertEqual([item["name"] for item in body["origins"]], ["Distribuidora", "REGAP"])
        cap = body["products"][0]
        self.assertEqual((cap["id"], cap["name"], cap["unit"], cap["sicro_codes"]), (CAP_ANP, "CAP 50/70", "t", ["M0104"]))
        self.assertIsNone(cap["adopted_origin_id"])
        self.assertEqual(
            [(item["code"], item["anp_product_id"], item["anp_product_name"]) for item in body["materials"]],
            [("M0104", CAP_ANP, "CAP 50/70"), ("M1946", EMULSION_ANP, "EMULSÃO RR-1C")],
        )
        self.assertTrue(all(item["delivered_price"] is None for item in cap["origins"]))

    def test_preco_posto_na_obra_por_origem_e_adotado(self):
        body = self.configure()
        self.assertEqual(body["bdi"]["factor"], "1.150000")
        self.assertEqual(body["target_month"], "2023-07-01")
        self.assertEqual((body["config"]["pis_percent"], body["config"]["cofins_percent"]), ("1.650", "7.600"))
        # Séries achadas pelo nome; a de Pavimentação que cobre 07/2014.
        self.assertEqual(body["indexes"]["acquisition"]["CAP"]["id"], SERIES_CAP.id)
        self.assertEqual(body["indexes"]["acquisition"]["EMULSAO"]["id"], SERIES_EMULSION.id)
        self.assertIsNone(body["indexes"]["acquisition"]["ADP"])
        self.assertEqual((body["indexes"]["transport"]["id"], body["indexes"]["transport_factor"]),
                         (PAVING.id, "1.500000"))
        self.assertEqual(body["freight_equation"]["fixed"], "26.939")

        cap, emulsion = body["products"]
        self.assertEqual((cap["family"], emulsion["family"], emulsion["modified"]), ("CAP", "EMULSAO", True))
        by_origin = {item["origin_id"]: item for item in cap["origins"]}
        refinery = by_origin[self.refinery.id]
        self.assertEqual(refinery["anp_month"], "2023-05-01")
        # CAP: 800 → 1000.
        self.assertEqual(refinery["adjustment_factor"], "1.250000")
        self.assertEqual(refinery["adjusted_price"], "3750.0000")
        self.assertEqual((refinery["icms"], refinery["tax_rate"]), ("18", "27.250"))
        # 3750 ÷ (1 − 0,2725) × 1,15.
        self.assertEqual(refinery["acquisition_price"], "5154.6392")
        self.assertEqual(refinery["price_with_taxes"], "5927.8351")
        # (26,939 + 0,253 × 500) × 1,5 = 230,1585; ÷ 0,82 × 1,15.
        self.assertEqual(refinery["freight_base"], "153.4390")
        self.assertEqual(refinery["freight"], "230.1585")
        self.assertEqual(refinery["freight_with_taxes"], "322.7833")
        self.assertEqual(refinery["delivered_price"], "6250.6184")
        self.assertEqual(refinery["freight_lines"], [{"via": "PV", "km": "500.000", "coefficient": "0.253",
                                                      "cost": "126.5000"}])

        distributor = by_origin[self.distributor.id]
        self.assertEqual(distributor["delivered_price"], "5061.5927")
        self.assertTrue(distributor["adopted"])
        self.assertEqual(cap["adopted_origin_id"], self.distributor.id)
        self.assertEqual(cap["adopted_price"], "5061.5927")
        self.assertEqual(cap["compared_origins"], 2)
        # Art. 5º: estudo com menos de 3 origens.
        self.assertTrue(any("CAP 50/70: o estudo comparativo tem 2" in message for message in body["messages"]))

        # A refinaria não tem preço da emulsão em MG.
        emulsion_refinery = next(i for i in emulsion["origins"] if i["origin_id"] == self.refinery.id)
        self.assertIn("ANP não tem preço", emulsion_refinery["error"])
        self.assertEqual(emulsion["adopted_origin_id"], self.distributor.id)

    def test_hipoteses_de_icms_obra_usina_e_origem(self):
        # Refinaria em MG, distribuidora em GO; obra em GO.
        self.asphalt.icms_edges = {("MG", "GO"): D("7")}
        self.asphalt.icms_table["GO"] = D("19")
        body = self.client.patch(self.url(), {"destination_uf": "GO", "icms_regime": "OBRA"}, format="json").json()
        self.assertEqual((body["destination_uf"], body["config"]["icms_regime"]), ("GO", "OBRA"))
        self.assertEqual([item["code"] for item in body["icms_regimes"]], ["OBRA", "USINA", "ORIGEM"])

        def origins(body):
            items = {item["origin_id"]: item for item in body["products"][0]["origins"]}
            return items[self.refinery.id], items[self.distributor.id]

        # Obra: interna de GO para todos; MG → GO = 7 + DIFAL 12.
        refinery, distributor = origins(body)
        self.assertEqual((refinery["icms"], refinery["icms_route"]), ("19", "MG → GO + DIFAL"))
        self.assertEqual((refinery["icms_interstate"], refinery["icms_difal"]), ("7", "12"))
        self.assertEqual((distributor["icms"], distributor["icms_route"], distributor["icms_difal"]),
                         ("19", "GO → GO", None))
        # 19 + 1,65 + 7,6.
        self.assertEqual(refinery["tax_rate"], "28.250")

        # Usina: a interestadual da origem para a obra.
        refinery, distributor = origins(self.client.patch(self.url(), {"icms_regime": "USINA"}, format="json").json())
        self.assertEqual((refinery["icms"], refinery["icms_route"], refinery["icms_difal"]), ("7", "MG → GO", None))
        self.assertEqual(distributor["icms"], "19")

        # Interna da origem (DNIT): MG 18.
        refinery, _ = origins(self.client.patch(self.url(), {"icms_regime": "ORIGEM"}, format="json").json())
        self.assertEqual((refinery["icms"], refinery["icms_route"]), ("18", "MG → MG"))

        # Aresta sem alíquota: a origem e os avisos dizem qual falta.
        body = self.client.patch(self.url(), {"icms_regime": "USINA", "destination_uf": "BA"}, format="json").json()
        refinery, _ = origins(body)
        self.assertIn("ICMS de MG → BA", refinery["error"])
        self.assertTrue(any("MG → BA" in message for message in body["messages"]))

        self.assertEqual(self.client.patch(self.url(), {"icms_regime": "X"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(self.url(), {"destination_uf": "XX"}, format="json").status_code, 400)
        body = self.client.patch(self.url(), {"destination_uf": ""}, format="json").json()
        self.assertEqual(body["destination_uf"], self.budget.source_file_uf.upper())

    def test_obra_e_o_padrao_da_hipotese_de_icms(self):
        from asphalt.models import AsphaltBudgetConfig

        AsphaltBudgetConfig.objects.filter(budget=self.budget).delete()
        self.assertEqual(self.client.get(self.url()).json()["config"]["icms_regime"], "OBRA")

    def test_pedagio_na_rota(self):
        self.configure()
        response = self.client.put(self.url("/routes"), {"routes": [
            {"origin_id": self.distributor.id, "km_pv": "30", "toll": "10"},
        ]}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(next(item for item in body["origins"] if item["id"] == self.distributor.id)["toll"],
                         "10.0000")
        distributor = next(i for i in body["products"][0]["origins"] if i["origin_id"] == self.distributor.id)
        # 51,7935 + 10.
        self.assertEqual((distributor["toll"], distributor["freight"]), ("10.0000", "61.7935"))

    def test_origens_pelo_tipo_do_art_4(self):
        from dataclasses import replace

        self.asphalt.origins_table[0] = replace(REFINERY, kind="refinaria")
        self.asphalt.origins_table[1] = replace(DISTRIBUTOR, kind="distribuidora")
        self.asphalt.prices_table["MG"][EMULSION_ANP] = AnpPrice(month("2023-07"), D("100"), "MG")
        body = self.configure()
        cap, emulsion = body["products"]
        # Emulsão: a refinaria não serve, mesmo mais barata.
        refinery = next(i for i in emulsion["origins"] if i["origin_id"] == REFINERY.id)
        self.assertFalse(refinery["eligible"])
        self.assertIn("industrialização", refinery["error"])
        self.assertEqual(emulsion["adopted_origin_id"], DISTRIBUTOR.id)
        # CAP: a distribuidora fora de capital não serve.
        distributor = next(i for i in cap["origins"] if i["origin_id"] == DISTRIBUTOR.id)
        self.assertFalse(distributor["eligible"])
        self.assertEqual(cap["adopted_origin_id"], REFINERY.id)

    def test_series_escolhidas_e_reajuste_que_falta(self):
        self.configure()
        body = self.client.patch(self.url(), {"index_transport_id": NEW_PAVING.id, "pis_percent": "0",
                                              "cofins_percent": "0"}, format="json").json()
        self.assertEqual(body["config"]["index_transport_id"], NEW_PAVING.id)
        self.assertEqual(body["indexes"]["transport"]["id"], NEW_PAVING.id)
        distributor = next(i for i in body["products"][0]["origins"] if i["origin_id"] == self.distributor.id)
        self.assertEqual(distributor["tax_rate"], "17.000")
        self.assertIsNone(distributor["delivered_price"])
        self.assertIsNotNone(distributor["price_with_taxes"])
        self.assertTrue(any(message.startswith("Reajuste do transporte") for message in body["messages"]))

        body = self.client.patch(self.url(), {"index_cap_id": 999}, format="json").json()
        self.assertTrue(any("Série de índice 999" in message for message in body["messages"]))
        self.assertIsNone(body["products"][0]["origins"][0]["price_with_taxes"])

    def test_sem_vinculo_pede_o_vinculo(self):
        from anp.models import BudgetAnpMaterial

        BudgetAnpMaterial.objects.all().delete()
        body = self.configure()
        self.assertEqual((body["products"], body["materials"]), ([], []))
        self.assertTrue(any("Vincule os materiais asfálticos" in message for message in body["messages"]))
        self.assertEqual(self.asphalt.price_calls, [])

    def test_dois_materiais_no_mesmo_produto_e_unidade_kg(self):
        link(self.budget, "M9001", CAP_ANP, "CAP 50/70", description="CAP em kg", unit="kg")
        link(self.budget, "M9002", CAP_ANP, "CAP 50/70", description="CAP em m3", unit="m3")
        body = self.configure()
        cap = next(item for item in body["products"] if item["id"] == CAP_ANP)
        self.assertEqual(cap["sicro_codes"], ["M0104", "M9001", "M9002"])
        self.assertEqual(len(body["products"]), 2)
        materials = {item["code"]: item for item in body["materials"]}
        # R$/t → R$/kg.
        self.assertEqual(materials["M0104"]["composition_price"], "4338.9831")
        self.assertEqual(materials["M9001"]["composition_price"], "4.3390")
        self.assertIsNone(materials["M9002"]["composition_price"])
        self.assertIn("unidade m3", materials["M9002"]["composition_error"])

    def test_origem_restrita_aos_materiais_listados(self):
        self.asphalt.origins_table[1] = OriginRecord(2, "Distribuidora", "Senador Canedo", "GO", ("M1946",), True)
        body = self.configure()
        cap = body["products"][0]
        self.assertEqual([item["origin_id"] for item in cap["origins"]], [self.refinery.id])
        self.assertEqual(cap["adopted_origin_id"], self.refinery.id)

    def test_rota_sem_km_e_apagada_e_origem_inativa_com_km_aparece(self):
        self.configure()
        response = self.client.put(self.url("/routes"), {"routes": [
            {"origin_id": self.refinery.id},
            {"origin_id": INACTIVE.id, "km_pv": "900"},
        ]}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(AsphaltOriginRoute.objects.filter(origin_id=self.refinery.id).exists())
        body = response.json()
        self.assertIn("Inativa", [item["name"] for item in body["origins"]])
        self.assertTrue(any("SP" in message for message in body["messages"]))

    def test_validacoes(self):
        response = self.client.put(self.url("/routes"), {"routes": [{"origin_id": 999, "km_pv": "1"}]},
                                   format="json")
        self.assertEqual(response.status_code, 400)
        response = self.client.patch(self.url(), {"budget_bdi_id": 999}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.patch(self.url(), {"pis_percent": "60"}, format="json").status_code, 400)
        response = self.client.patch(self.url(), {"index_emulsion_id": 7, "destination": "Canteiro"},
                                     format="json")
        self.assertEqual(response.status_code, 200)
        config = AsphaltBudgetConfig.objects.get(budget=self.budget)
        self.assertEqual((config.index_emulsion_id, config.destination), (7, "Canteiro"))

    def test_orcamento_finalizado_nao_muda(self):
        self.budget.status = "FINALIZED"
        self.budget.save(update_fields=["status"])
        self.assertEqual(self.client.patch(self.url(), {"destination": "x"}, format="json").status_code, 409)
        self.assertEqual(self.client.get(self.url()).status_code, 200)

    def test_pricebook_fora_do_ar_vira_mensagem(self):
        self.asphalt.error = "Não foi possível consultar os preços."
        body = self.client.get(self.url()).json()
        self.assertEqual(body["products"], [])
        self.assertIn("Não foi possível consultar os preços.", body["messages"])

    def test_escopo(self):
        self.authenticate("budgets:budgets:read")
        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.client.patch(self.url(), {"destination": "x"}, format="json").status_code, 403)

    def test_origem_que_saiu_do_pricebook(self):
        self.configure()
        self.asphalt.origins_table = [DISTRIBUTOR]
        body = self.client.get(self.url()).json()
        self.assertEqual([item["id"] for item in body["origins"]], [DISTRIBUTOR.id])
        self.assertTrue(any("não existem mais" in message for message in body["messages"]))
        # Apagar a distância dela não consulta as origens.
        self.asphalt.error = "fora do ar"
        response = self.client.put(self.url("/routes"), {"routes": [{"origin_id": REFINERY.id}]}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(AsphaltOriginRoute.objects.filter(origin_id=REFINERY.id).exists())
        response = self.client.put(self.url("/routes"), {"routes": [{"origin_id": 2, "km_pv": "5"}]}, format="json")
        self.assertEqual(response.status_code, 502)


    # Sugestão dos km pelas coordenadas da obra e da origem (refinarias importadas).
    def test_sugere_km_pelas_coordenadas_e_fator(self):
        from dataclasses import replace

        refinery = replace(REFINERY, kind="refinaria", latitude=D("-19.977100"), longitude=D("-44.095700"))
        self.asphalt.origins_table[0] = refinery
        body = self.client.get(self.url()).json()
        regap = next(item for item in body["origins"] if item["id"] == REFINERY.id)
        self.assertIsNone(regap["suggested_km"])
        self.assertIn("ponto do canteiro", " ".join(body["messages"]))

        # Obra em Belo Horizonte (Praça Sete): ~22 km em linha reta da REGAP.
        body = self.client.patch(self.url(), {
            "destination_latitude": "-19.919100", "destination_longitude": "-43.938600",
        }, format="json").json()
        self.assertEqual(body["config"]["route_factor"], "1.30")
        regap = next(item for item in body["origins"] if item["id"] == REFINERY.id)
        self.assertEqual((regap["kind"], regap["latitude"]), ("refinaria", "-19.977100"))
        self.assertEqual(regap["straight_km"], "17.6")
        self.assertEqual(regap["suggested_km"], "22.9")
        self.assertNotIn("ponto do canteiro", " ".join(body["messages"]))
        # O ponto da obra é o do canteiro de obras do orçamento.
        self.budget.refresh_from_db()
        self.assertEqual((self.budget.site_latitude, self.budget.site_longitude), (D("-19.919100"), D("-43.938600")))
        # Distribuidora sem coordenadas: sem sugestão.
        other = next(item for item in body["origins"] if item["id"] == DISTRIBUTOR.id)
        self.assertIsNone(other["suggested_km"])

        body = self.client.patch(self.url(), {"route_factor": "1.5"}, format="json").json()
        regap = next(item for item in body["origins"] if item["id"] == REFINERY.id)
        self.assertEqual(regap["suggested_km"], "26.4")
        # A sugestão não grava rota.
        self.assertFalse(AsphaltOriginRoute.objects.exists())

    def test_coordenadas_da_obra_validadas(self):
        bad = self.client.patch(self.url(), {"destination_latitude": "-19.9"}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("juntas", str(bad.json()))
        self.assertEqual(self.client.patch(self.url(), {"route_factor": "0.9"}, format="json").status_code, 400)
        cleared = self.client.patch(
            self.url(), {"destination_latitude": None, "destination_longitude": None}, format="json"
        )
        self.assertIsNone(cleared.json()["config"]["destination_latitude"])


class StraightKmTests(SimpleTestCase):
    def test_haversine(self):
        from asphalt.domain import straight_km

        # Brasília → Goiânia: ~178 km em linha reta.
        self.assertEqual(straight_km(D("-15.7939"), D("-47.8828"), D("-16.6869"), D("-49.2648")), D("177.8"))
        self.assertEqual(straight_km(0, 0, 0, 0), D("0.0"))


class AdapterTests(SimpleTestCase):
    def test_origens_do_pricebook(self):
        from asphalt.adapters import ORIGINS_PATH, PricebookAsphaltAdapter

        adapter = PricebookAsphaltAdapter(base_url="http://x", token="t")
        rows = [{"id": 5, "name": "REGAP", "municipality": "Betim", "uf": "mg",
                 "material_codes": ["m0104"], "active": False, "notes": ""}]
        with patch.object(PricebookAsphaltAdapter, "_rows", return_value=rows) as reader:
            self.assertEqual(adapter.origins(), [OriginRecord(5, "REGAP", "Betim", "MG", ("M0104",), False)])
        self.assertEqual(reader.call_args.args[0], ORIGINS_PATH)

        rows[0].update(kind="refinaria", latitude="-19.977100", longitude="-44.095700")
        with patch.object(PricebookAsphaltAdapter, "_rows", return_value=rows):
            record = adapter.origins()[0]
        self.assertEqual((record.kind, record.latitude, record.longitude), ("refinaria", D("-19.977100"), D("-44.095700")))

    def test_grafo_do_icms(self):
        from asphalt.adapters import ICMS_PATH, PricebookAsphaltAdapter

        adapter = PricebookAsphaltAdapter(base_url="http://x", token="t")
        rows = [
            {"origin_uf": "MG", "destination_uf": "GO", "rate": "7.0000"},
            {"origin_uf": "GO", "destination_uf": "GO", "rate": "19.0000"},
            {"origin_uf": "SP", "destination_uf": "GO", "rate": None},
            {"origin_uf": "go", "destination_uf": "df", "rate": "12.0000"},
        ]
        with patch.object(PricebookAsphaltAdapter, "_rows", return_value=rows) as reader:
            self.assertEqual(adapter.icms_graph(), {("MG", "GO"): D("7"), ("GO", "GO"): D("19"),
                                                    ("SP", "GO"): None, ("GO", "DF"): D("12")})
        self.assertEqual(reader.call_args.args, (ICMS_PATH, {}))
        self.assertTrue(ICMS_PATH.endswith("/buscar-aliquotas-icms-interestaduais/"))

    def test_ultimo_preco_da_uf_e_regiao_quando_falta(self):
        from asphalt.adapters import PricebookAsphaltAdapter, months_back

        self.assertEqual(months_back(date(2023, 7, 1), 24), date(2021, 7, 1))

        adapter = PricebookAsphaltAdapter(base_url="http://x", token="t")
        # Preço da ANP em R$/kg, por produto; o cálculo usa R$/t.
        rows = {
            ("UF", "GO"): [
                {"product": 1, "month": "2023-05-01", "price": "3.000000"},
                {"product": 1, "month": "2023-06-01", "price": "3.100000"},
                {"product": 9, "month": "2023-06-01", "price": None},
            ],
            ("RG", "CO"): [
                {"product": 1, "month": "2023-07-01", "price": "0.009000"},
                {"product": 2, "month": "2023-07-01", "price": "2.500000"},
            ],
        }
        with patch.object(PricebookAsphaltAdapter, "_rows",
                          side_effect=lambda path, params: rows[(params["scope"], params["locality"])]) as reader:
            prices = adapter.prices("go", date(2023, 7, 1))
        self.assertIn("buscar-precos-asfalticos-anp", reader.call_args.args[0])
        self.assertEqual(prices[1].price, D("3100.0000"))
        self.assertEqual(prices[1].locality, "GO")
        self.assertEqual(prices[2].price, D("2500.0000"))
        self.assertEqual(prices[2].locality, "região CO")
        self.assertNotIn(9, prices)


class AsphaltSubstitutionTests(AsphaltBase):
    """Material asfáltico do SICRO substituído pelo material com o preço
    calculado (ANP reajustada + ICMS + PIS + COFINS, sem BDI e frete), recalculado a cada
    cálculo."""

    def substitute(self, **data):
        return self.client.post(
            f"/budgets/{self.budget.pk}/input-substitutions",
            {"group": "MA", "source": "ASPHALT", "sicro_code": "M0104", **data},
            format="json",
        )

    def values(self):
        from app.api.abc_views import budget_calculation_request
        from app.models import Budget

        request = budget_calculation_request(Budget.objects.get(pk=self.budget.pk))
        return {item.code: item.engine_data() for item in request.input_values}

    def test_preco_de_composicao_na_tela(self):
        body = self.client.get(self.url()).json()
        cap = body["materials"][0]
        # Sem rota: a origem de menor aquisição (GO: 3200 ÷ (1 − 0,2625)).
        self.assertEqual((cap["composition_price"], cap["composition_origin"]), ("4338.9831", "Distribuidora"))
        self.assertIsNone(cap["freight_price"])
        self.assertIsNone(cap["substitution"])
        body = self.configure()
        cap = body["materials"][0]
        # Com rota, a adotada (menor posto na obra); sem BDI e sem frete.
        self.assertEqual(cap["adopted_origin_id"], self.distributor.id)
        self.assertEqual(cap["composition_price"], "4338.9831")
        # Transporte da adotada com ICMS, sem BDI.
        self.assertEqual((cap["freight_price"], cap["freight_origin"]), ("62.4018", "Distribuidora"))

    def test_substitui_e_o_calculo_usa_o_preco_recalculado(self):
        response = self.substitute()
        self.assertEqual(response.status_code, 201, response.content)
        row = response.json()
        self.assertEqual(
            (row["source"], row["code"], row["description"], row["sicro_unit"], row["value"]),
            ("ASPHALT", "CT-MA-001", "CAP 50/70 (ANP + ICMS + PIS + COFINS)", "t", None),
        )
        cap = self.client.get(self.url()).json()["materials"][0]
        self.assertEqual(cap["substitution"]["code"], "CT-MA-001")

        self.assertEqual(
            self.values()["M0104"],
            {"code": "M0104", "value": "4338.9831", "classification": None, "group": "MA", "unit": "t",
             "substitute_code": "CT-MA-001", "substitute_description": "CAP 50/70 (ANP + ICMS + PIS + COFINS)"},
        )
        # A ANP mudou: o cálculo seguinte já usa o preço novo.
        self.asphalt.prices_table["GO"][CAP_ANP] = AnpPrice(month("2023-07"), D("3320"), "GO")
        self.assertEqual(self.values()["M0104"]["value"], "4501.6949")

        # Vínculo trocado: a descrição segue o produto da ANP (gravada e no cálculo).
        from anp.application import sync_substitution_descriptions
        from input_values.models import BudgetInputSubstitution

        self.budget.anp_materials.filter(sicro_code="M0104").update(anp_product_name="CAP 30/45")
        self.assertEqual(self.values()["M0104"]["substitute_description"], "CAP 30/45 (ANP + ICMS + PIS + COFINS)")
        sync_substitution_descriptions(self.budget)
        self.assertEqual(BudgetInputSubstitution.objects.get(pk=row["id"]).description,
                         "CAP 30/45 (ANP + ICMS + PIS + COFINS)")

        # O valor não se altera à mão.
        response = self.client.patch(f"/input-substitutions/{row['id']}", {"value": "1"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["value"])

    def test_sem_preco_fica_o_sicro_com_aviso(self):
        from app.models import Budget
        from own_items.pricing import budget_engine_values

        self.assertEqual(self.substitute().status_code, 201)
        self.asphalt.prices_table = {}
        result = budget_engine_values(Budget.objects.get(pk=self.budget.pk))
        self.assertNotIn("M0104", [item.code for item in result.values])
        self.assertTrue(any("M0104: sem preço calculado" in message for _, message in result.issues))

    def test_migracao_poe_a_descricao_da_anp(self):
        import importlib

        from django.apps import apps

        from input_values.models import BudgetInputSubstitution

        row = BudgetInputSubstitution.objects.get(pk=self.substitute().json()["id"])
        BudgetInputSubstitution.objects.filter(pk=row.pk).update(description="Cimento asfáltico CAP 50/70 (ANP + ICMS)")
        module = importlib.import_module("input_values.migrations.0006_descricao_anp_na_substituicao")
        module.anp_descriptions(apps, None)
        row.refresh_from_db()
        self.assertEqual(row.description, "CAP 50/70 (ANP + ICMS + PIS + COFINS)")

    def test_validacoes(self):
        self.assertEqual(self.substitute(sicro_code="M9999").status_code, 400)
        self.assertEqual(self.substitute(group="EQ").status_code, 400)
        # Sem vínculo com produto da ANP no orçamento.
        self.budget.anp_materials.filter(sicro_code="M0104").delete()
        self.assertEqual(self.substitute().status_code, 400)


class AsphaltCompositionBase(AsphaltBase):
    """Serviço S1 e criação das composições pela API."""

    def setUp(self):
        super().setUp()
        from app.models import BudgetService

        self.service = BudgetService.objects.create(
            budget=self.budget, code="S1", description="Fornecimento de CAP", unit="t", quantity=D("100")
        )

    def create(self, **body):
        return self.client.post(self.url("/compositions"), {
            "material_code": "M0104", "kind": "TRANSPORT", "factor": "0.05", "budget_bdi_id": self.link.pk,
            "service_id": self.service.pk, **body,
        }, format="json")

    def structure(self, code):
        from own_items.models import OwnItem

        item = OwnItem.objects.get(code=code)
        return item, [(row.input_group, row.code, row.unit, row.quantity) for row in item.composition_items.all()]



class AsphaltCompositionTests(AsphaltCompositionBase):
    """"Aquisição de" e "Transporte de" o material escolhido, cada uma no seu serviço."""

    def test_cria_transporte_no_servico(self):
        from own_items.compositions import budget_compositions
        from own_items.models import OwnItem

        self.configure()
        response = self.create()
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        created = body["created"]
        self.assertEqual((created["kind"], created["code"]), ("TRANSPORT", "PC-0001"))
        self.assertEqual(created["warnings"], [])

        transport, rows = self.structure("PC-0001")
        # O nome leva a descrição da ANP, sem a origem; o frete da portaria é um insumo próprio (t).
        self.assertEqual(transport.description, "Transporte de CAP 50/70")
        self.assertEqual((transport.unit, transport.production), ("t", D("1")))
        self.assertEqual(rows, [("MA", "PM-0001", "t", D("1"))])
        freight = OwnItem.objects.get(code="PM-0001")
        self.assertEqual(
            (freight.kind, freight.unit),
            ("MA", "t"),
        )
        self.assertEqual(
            freight.description,
            "Frete de CAP 50/70 (ANP) - Portaria DNIT 1977/2017",
        )

        composition = self.service.compositions.get()
        self.assertEqual(
            (composition.composition_id, composition.factor, composition.budget_bdi_id),
            ("PC-0001", D("0.05"), self.link.pk),
        )
        self.assertEqual({item.code for item in budget_compositions(self.budget)}, {"PC-0001"})

        own = body["materials"][0]["own_composition"]
        self.assertEqual(own["transport"]["code"], "PC-0001")
        self.assertEqual(own["transport"]["service_ids"], [self.service.pk])
        self.assertIsNone(own["acquisition"])
        self.assertEqual(own["origin_name"], "Distribuidora")
        self.assertEqual(own["freight_item"]["code"], "PM-0001")

    def test_frete_no_calculo_recalculado_e_aviso_sem_preco(self):
        from app.models import Budget
        from own_items.pricing import budget_engine_values

        self.configure()
        self.assertEqual(self.create().status_code, 201)

        def values():
            result = budget_engine_values(Budget.objects.get(pk=self.budget.pk))
            return {item.code: item.value for item in result.values}, result.issues

        found, issues = values()
        # Transporte da Distribuidora com ICMS, sem BDI.
        self.assertEqual(found["PM-0001"], D("62.4018"))
        self.assertFalse([message for _, message in issues if "PM-0001" in message])
        # Mais km: o cálculo seguinte já usa o frete novo, sem recriar.
        self.client.put(self.url("/routes"), {"routes": [{"origin_id": self.distributor.id, "km_pv": "40"}]},
                        format="json")
        self.assertEqual(values()[0]["PM-0001"], D("66.9741"))
        # Sem distância em nenhuma origem: aviso e sem valor.
        self.client.put(self.url("/routes"), {"routes": [{"origin_id": self.distributor.id},
                                                         {"origin_id": self.refinery.id}]}, format="json")
        found, issues = values()
        self.assertNotIn("PM-0001", found)
        self.assertTrue(any("PM-0001: frete de M0104 sem preço" in message for _, message in issues))
        self.assertFalse(any("PM-0001" in message and "sem preço do projeto" in message for _, message in issues))

    def test_cria_aquisicao_no_seu_servico_com_outro_bdi(self):
        from app.models import BudgetService
        from bdi.models import BDI, BudgetBDI

        self.configure()
        other = BDI.objects.create(name="BDI diferenciado", slug="bdi-diferenciado", method=self.link.bdi.method)
        materials_bdi = BudgetBDI.objects.create(budget=self.budget, bdi=other)
        acquisition_service = BudgetService.objects.create(
            budget=self.budget, code="S2", description="Aquisição de CAP", unit="t", quantity=D("100")
        )
        self.assertEqual(self.create().status_code, 201)
        response = self.create(kind="ACQUISITION", service_id=acquisition_service.pk, factor="1",
                               budget_bdi_id=materials_bdi.pk)
        self.assertEqual(response.status_code, 201, response.content)
        created = response.json()["created"]
        self.assertEqual((created["kind"], created["code"]), ("ACQUISITION", "PC-0002"))
        self.assertEqual(created["warnings"], [])
        # A aquisição substitui o material do SICRO pelo preço calculado.
        substitution = self.budget.input_substitutions.get(sicro_code="M0104")
        self.assertEqual((substitution.source, substitution.group, substitution.sicro_unit, substitution.code),
                         ("ASPHALT", "MA", "t", "CT-MA-001"))
        self.assertEqual(substitution.description, "CAP 50/70 (ANP + ICMS + PIS + COFINS)")
        # Criar de novo não duplica.
        self.create(kind="ACQUISITION", service_id=acquisition_service.pk, factor="1", budget_bdi_id=materials_bdi.pk)
        self.assertEqual(self.budget.input_substitutions.filter(sicro_code="M0104").count(), 1)

        acquisition, rows = self.structure("PC-0002")
        self.assertEqual(acquisition.description, "Aquisição de CAP 50/70")
        self.assertEqual((acquisition.unit, acquisition.production), ("t", D("1")))
        self.assertEqual(rows, [("MA", "M0104", "t", D("1"))])
        # O material leva a descrição da ANP.
        self.assertEqual(acquisition.composition_items.get().description, "CAP 50/70 (ANP) - SICRO M0104")
        composition = acquisition_service.compositions.get()
        self.assertEqual((composition.composition_id, composition.budget_bdi_id), ("PC-0002", materials_bdi.pk))
        # O transporte continua no serviço dele.
        self.assertEqual(self.service.compositions.get().composition_id, "PC-0001")

        own = response.json()["materials"][0]["own_composition"]
        self.assertEqual((own["acquisition"]["code"], own["transport"]["code"]), ("PC-0002", "PC-0001"))

    def test_aquisicao_nao_precisa_de_frete(self):
        response = self.create(kind="ACQUISITION")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.structure("PC-0001")[0].description, "Aquisição de CAP 50/70")

    def test_aquisicao_respeita_valor_de_insumo_e_cotacao(self):
        from input_values.models import BudgetInputSubstitution, BudgetInputValue

        BudgetInputValue.objects.create(budget=self.budget, code="M0104", value=D("10"))
        created = self.create(kind="ACQUISITION").json()["created"]
        self.assertIn("Valores de insumo", created["warnings"][0])
        self.assertFalse(self.budget.input_substitutions.exists())

        BudgetInputValue.objects.all().delete()
        BudgetInputSubstitution.objects.create(
            budget=self.budget, group="MA", source="QUOTATION", sicro_code="M0104", code="CT-MA-009",
            description="CAP cotado", value=D("4000"),
        )
        created = self.create(kind="ACQUISITION").json()["created"]
        self.assertIn("cotação (CT-MA-009)", created["warnings"][0])

    def test_criar_de_novo_atualiza_o_transporte_e_o_nome(self):
        from own_items.models import OwnItem

        self.configure()
        self.assertEqual(self.create().status_code, 201)
        OwnItem.objects.filter(code="PC-0001").update(description="Transporte de CAP - origem Distribuidora")
        self.client.put(self.url("/routes"), {"routes": [{"origin_id": self.distributor.id, "km_pv": "40"}]},
                        format="json")
        response = self.create(factor="0.06")
        self.assertEqual(response.status_code, 201, response.content)
        transport, rows = self.structure("PC-0001")
        # O mesmo insumo de frete.
        self.assertEqual(rows, [("MA", "PM-0001", "t", D("1"))])
        self.assertEqual(OwnItem.objects.filter(kind="MA").count(), 1)
        self.assertEqual(transport.description, "Transporte de CAP 50/70")
        composition = self.service.compositions.get()
        self.assertEqual(composition.factor, D("0.06"))

    def test_servico_novo(self):
        self.configure()
        response = self.create(service_id=None, new_service={"description": "Transporte de CAP 50/70", "unit": "t",
                                                             "quantity": "12"})
        self.assertEqual(response.status_code, 201, response.content)
        service = self.budget.services.get(pk=response.json()["created"]["service_id"])
        self.assertEqual((service.code, service.quantity), ("PC-0001", D("12")))
        self.assertEqual(service.compositions.get().composition_id, "PC-0001")

    def test_sem_transporte_calculado_recusa(self):
        response = self.create()
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("nenhuma origem com transporte calculado", response.json()["detail"])

    def test_validacoes(self):
        from app.models import Budget

        self.configure()
        self.assertEqual(self.create(budget_bdi_id=99999).status_code, 400)
        self.assertEqual(self.create(service_id=None).status_code, 400)
        self.assertEqual(self.create(factor="0").status_code, 400)
        self.assertEqual(self.create(material_code="M9999").status_code, 400)
        self.assertEqual(self.create(kind="OUTRO").status_code, 400)
        self.assertEqual(self.create(kind=None).status_code, 400)
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)
        self.assertEqual(self.create().status_code, 409)


class RemoveCombinedMigrationTests(AsphaltCompositionBase):
    """Migração 0007: tira a antiga "Fornecimento e transporte" dos orçamentos."""

    def combined(self, budget, service):
        from app.models import BudgetComposition
        from asphalt.models import AsphaltComposition
        from own_items.models import OwnCompositionItem, OwnItem

        project = budget.project
        item = OwnItem.objects.create(
            kind=OwnItem.Kind.COMPOSITION, code=f"PC-09{budget.pk:02d}", description="Fornecimento e transporte de CAP",
            unit="t", team_id=project.team_id, owner_user_id=project.owner_user_id, production=D("1"),
        )
        OwnCompositionItem.objects.create(composition=item, input_group="MA", code="M0104", quantity=D("1"))
        BudgetComposition.objects.create(
            budget=budget, service=service, composition_id=item.code, reference_base_date="2023-07-01", factor=D("1"),
        )
        AsphaltComposition.objects.update_or_create(
            budget=budget, material_code="M0104", defaults={"combined": item}
        )
        return item

    def run_migration(self):
        import importlib

        from django.apps import apps

        module = importlib.import_module("asphalt.migrations.0007_remover_fornecimento_e_transporte")
        module.remove_combined(apps, None)

    def test_remove_do_orcamento_e_apaga_o_item_sem_uso(self):
        from asphalt.models import AsphaltComposition
        from own_items.models import OwnItem

        self.configure()
        self.assertEqual(self.create().status_code, 201)
        item = self.combined(self.budget, self.service)
        self.run_migration()

        self.assertEqual([c.composition_id for c in self.service.compositions.all()], ["PC-0001"])
        record = AsphaltComposition.objects.get(budget=self.budget)
        self.assertIsNone(record.combined)
        self.assertEqual(record.transport.code, "PC-0001")
        self.assertFalse(OwnItem.objects.filter(pk=item.pk).exists())
        # O serviço fica, com a quantidade.
        self.service.refresh_from_db()
        self.assertEqual(self.service.quantity, D("100"))

    def test_orcamento_finalizado_nao_muda_e_o_item_fica(self):
        from app.models import Budget, BudgetService
        from asphalt.models import AsphaltComposition
        from own_items.models import OwnItem

        finalized = Budget.objects.create(
            project=self.budget.project, source_file_uf="DF", methodology="SC", type_system="ON",
            monetary_base_date="2023-07-01", status=Budget.Status.FINALIZED,
        )
        service = BudgetService.objects.create(budget=finalized, code="S1", description="S", unit="t", quantity=D("1"))
        item = self.combined(finalized, service)
        draft_item = self.combined(self.budget, self.service)
        self.run_migration()

        self.assertEqual(service.compositions.get().composition_id, item.code)
        self.assertEqual(AsphaltComposition.objects.get(budget=finalized).combined, item)
        self.assertTrue(OwnItem.objects.filter(pk=item.pk).exists())
        self.assertFalse(self.service.compositions.exists())
        self.assertFalse(OwnItem.objects.filter(pk=draft_item.pk).exists())


class GeneratedItemsFollowProjectTests(AsphaltCompositionBase):
    """Projeto que ganha equipe depois: as composições geradas vão junto."""

    def test_equipe_nova_leva_aquisicao_e_transporte_e_renomeia_o_repetido(self):
        from own_items.compositions import budget_compositions
        from own_items.models import OwnItem

        self.configure()
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.create(kind="ACQUISITION").status_code, 201)
        project = self.budget.project
        self.assertEqual((project.team_id, project.owner_user_id), (None, None))
        # A equipe já tem um PC-0001 (de outro projeto).
        OwnItem.objects.create(kind="CO", code="PC-0001", description="Outra", unit="m", team_id=7, production=1)

        project.team_id = 7
        project.save()

        moved = OwnItem.objects.filter(team_id=7).exclude(description="Outra")
        self.assertEqual(sorted(moved.values_list("code", flat=True)), ["PC-0002", "PC-0003", "PM-0001"])
        transport = OwnItem.objects.get(team_id=7, description__startswith="Transporte de")
        self.assertEqual(transport.code, "PC-0003")
        # A composição do serviço e o cálculo acham o código novo.
        self.assertEqual(sorted(self.service.compositions.values_list("composition_id", flat=True)),
                         ["PC-0002", "PC-0003"])
        self.assertEqual(
            sorted(item.code for item in budget_compositions(self.budget)), ["PC-0002", "PC-0003"]
        )
        self.assertEqual(transport.composition_items.get().code, "PM-0001")

    def test_migration_leva_os_orfaos(self):
        from app.models import BudgetComposition, CanteiroComposition, Project
        from asphalt.models import AsphaltComposition
        from mobilization.models import MobilizationComposition
        from own_items.models import OwnCompositionItem, OwnItem
        from own_items.relocate import relocate_generated_items

        self.configure()
        self.create()
        # Equipe gravada sem passar pelo save (como no banco antigo).
        Project.objects.filter(pk=self.budget.project_id).update(team_id=3)
        project = Project.objects.get(pk=self.budget.project_id)
        log = relocate_generated_items(
            project, OwnItem=OwnItem, OwnCompositionItem=OwnCompositionItem, BudgetComposition=BudgetComposition,
            AsphaltComposition=AsphaltComposition, CanteiroComposition=CanteiroComposition,
            MobilizationComposition=MobilizationComposition,
        )
        self.assertEqual(sorted(log), ["PC-0001", "PM-0001"])
        self.assertFalse(OwnItem.objects.filter(team_id__isnull=True).exists())
        # Segunda vez não faz nada.
        self.assertEqual(relocate_generated_items(
            project, OwnItem=OwnItem, OwnCompositionItem=OwnCompositionItem, BudgetComposition=BudgetComposition,
            AsphaltComposition=AsphaltComposition, CanteiroComposition=CanteiroComposition,
            MobilizationComposition=MobilizationComposition,
        ), [])


class FakeAsphaltMany(FakeAsphalt):
    """Pricebook com prices_many: as UFs de origem numa chamada."""

    def __init__(self):
        super().__init__()
        self.many_calls = []

    def prices_many(self, ufs, target):
        self.many_calls.append((list(ufs), target))
        return {uf: dict(self.prices_table.get(uf, {})) for uf in ufs}


class AsphaltPricesManyTests(AsphaltBase):
    def setUp(self):
        super().setUp()
        self.asphalt = FakeAsphaltMany()
        patcher = patch("asphalt.application.get_asphalt_prices", return_value=self.asphalt)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_ufs_de_origem_numa_chamada_com_o_mesmo_preco(self):
        body = self.configure()

        self.assertEqual(self.asphalt.price_calls, [])
        self.assertTrue(self.asphalt.many_calls)
        self.assertTrue(all(ufs == ["GO", "MG"] for ufs, _ in self.asphalt.many_calls))
        cap = body["products"][0]
        refinery = {item["origin_id"]: item for item in cap["origins"]}[self.refinery.id]
        self.assertEqual(refinery["price_with_taxes"], "5927.8351")  # o mesmo do teste de uma UF por vez


class PricesManyAdapterTests(SimpleTestCase):
    def test_duas_consultas_paginadas_e_a_regiao_completa_a_uf(self):
        from unittest.mock import Mock

        from asphalt import adapters
        from asphalt.adapters import PricebookAsphaltAdapter

        def response(rows):
            item = Mock(status_code=200)
            item.json.return_value = {"results": rows}
            return item

        row = lambda locality, product, month_, price: {  # noqa: E731
            "locality": locality, "product": product, "month": month_, "price": price,
        }
        session = Mock()
        session.get.side_effect = [
            response([row("GO", 1, "2023-06-01", "3.1"), row("MG", 1, "2023-05-01", "3.0")]),  # UF, página 1
            response([row("GO", 1, "2023-07-01", "3.2")]),  # UF, página 2 (menor que a página)
            response([row("CO", 2, "2023-07-01", "2.5"), row("SE", 2, "2023-06-01", "2.4")]),  # regiões
            response([]),  # regiões, página 2 (a 1 veio cheia)
        ]
        adapter = PricebookAsphaltAdapter(base_url="https://m", token="t", session=session)

        with patch.object(adapters, "PAGE", 2):
            prices = adapter.prices_many(["GO", "MG"], date(2023, 7, 1))

        self.assertEqual(session.get.call_count, 4)
        first = session.get.call_args_list[0].kwargs["params"]
        self.assertEqual((first["scope"], first["locality__in"], first["offset"]), ("UF", "GO,MG", "0"))
        self.assertEqual(session.get.call_args_list[2].kwargs["params"]["locality__in"], "CO,SE")
        self.assertEqual(prices["GO"][1].price, D("3200.0000"))  # o mais recente das duas páginas
        self.assertEqual(prices["GO"][2].locality, "região CO")
        self.assertEqual(prices["MG"][2].locality, "região SE")
