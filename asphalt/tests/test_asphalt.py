"""UC-11: materiais asfálticos, preço posto na obra por origem."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase

from asphalt.domain import (
    AnpPrice,
    Material,
    MaterialFreight,
    Origin,
    OriginRecord,
    Transport,
    adopt,
    origin_result,
)
from asphalt.models import AsphaltBudgetConfig, AsphaltOriginRoute
from bdi.models import BDI, BDIMethod, BDIQuota, BudgetBDI
from quotations.domain.sicro import PricebookError
from quotations.test_api import QuotationAPITestBase, month

D = Decimal
CAP = Material("M0104", "Cimento asfáltico CAP 50/70", "t")
EMULSION = Material("M1946", "Emulsão asfáltica RR-1C", "t")
# Produtos da ANP (id do pricebook-engine).
CAP_ANP, EMULSION_ANP = 1, 2
TRANSPORTS = {
    "RP": Transport("RP", "5914359", "Transporte em revestimento primário"),
    "PV": Transport("PV", "5914374", "Transporte em rodovia pavimentada"),
}
PRICES = {"5914359": D("2.00"), "5914374": D("1.00")}


def km(ln="0", rp="0", pv="0", fo="0"):
    return {"LN": D(ln), "RP": D(rp), "PV": D(pv), "FO": D(fo)}


def origin(id=1, uf="MG", codes=(), **distances):
    return Origin(id, f"Origem {id}", "Betim", uf, tuple(codes), km(**distances))


def calc(item=None, **overrides):
    args = {
        "origin": item or origin(rp="10", pv="100"),
        "icms": D("17"),
        "anp": AnpPrice(date(2023, 5, 1), D("3000"), "MG"),
        "adjustment": (D("1.1"), None),
        "target": date(2023, 7, 1),
        "bdi_factor": D("1.15"),
        "freight_data": MaterialFreight(D("1"), TRANSPORTS),
        "prices": PRICES,
    }
    args.update(overrides)
    return origin_result(**args)


class AsphaltDomainTests(SimpleTestCase):
    def test_icms_por_dentro_e_bdi_sobre_preco_e_frete(self):
        result = calc()
        self.assertEqual(result.adjusted_price, D("3300.0000"))
        # 3300 ÷ (1 − 0,17) × 1,15.
        self.assertEqual(result.price_with_taxes, D("4572.2892"))
        # 10 km × 2,00 + 100 km × 1,00 = 120 R$/t.
        self.assertEqual(result.freight, D("120.0000"))
        self.assertEqual(result.freight_with_taxes, D("166.2651"))
        self.assertEqual(result.delivered_price, D("4738.5543"))
        self.assertEqual([(line.via, line.cost) for line in result.freight_lines],
                         [("RP", D("20.0000")), ("PV", D("100.0000"))])
        self.assertIsNone(result.error)

    def test_massa_por_unidade_no_frete(self):
        result = calc(freight_data=MaterialFreight(D("0.001"), TRANSPORTS))
        self.assertEqual(result.freight, D("0.1200"))

    def test_mensagens(self):
        self.assertIn("ANP não tem preço", calc(anp=None).error)
        self.assertEqual(calc(adjustment=(None, "IGP-DI: índice de 07/2023 ainda não publicado.")).error,
                         "IGP-DI: índice de 07/2023 ainda não publicado.")
        no_icms = calc(icms=None)
        self.assertIsNone(no_icms.price_with_taxes)
        self.assertIn("ICMS de MG", no_icms.error)
        self.assertIsNone(no_icms.delivered_price)
        self.assertIn("BDI", calc(bdi_factor=None).error)
        self.assertIn("ferrovia", calc(origin(fo="5")).error)
        self.assertIn("5914374", calc(prices={"5914359": D("2")}).error)
        without_km = calc(origin())
        self.assertEqual(without_km.delivered_price, D("4572.2892"))
        self.assertIn("Sem distância", without_km.error)

    def test_sem_transporte_no_sicro_calcula_o_preco_com_tributos(self):
        # O SICRO não transporta o asfalto nas composições: o frete fica
        # pendente, mas o preço com ICMS e BDI sai.
        result = calc(freight_data=None)
        self.assertEqual(result.price_with_taxes, D("4572.2892"))
        self.assertIsNone(result.delivered_price)
        self.assertIn("escolha o transporte dos materiais asfálticos", result.error)

    def test_adota_a_menor_entre_as_que_tem_distancia(self):
        far = calc(origin(1, pv="500"))
        near = calc(origin(2, pv="30"))
        without_km = calc(origin(3))
        adopt([far, near, without_km])
        self.assertEqual([far.adopted, near.adopted, without_km.adopted], [False, True, False])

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

    def icms(self):
        return dict(self.icms_table)

    def prices(self, uf, target):
        self.price_calls.append((uf, target))
        return dict(self.prices_table.get(uf, {}))


class TransportSource:
    """Composições de transporte do SICRO (descrição) para o transporte escolhido no orçamento."""

    known = {
        "5914359": {"generic_item": "5914359", "generic_description": "Caminhão tanque - RP"},
        "5914374": {"generic_item": "5914374", "generic_description": "Caminhão tanque - PV"},
    }

    def __init__(self):
        self.asked = None

    def structures(self, codes, data_base):
        self.asked = (tuple(codes), data_base)
        return {code: self.known[code] for code in codes if code in self.known}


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
        for name, value in (("get_asphalt_prices", self.asphalt), ("get_adjustment_indexes", self.indexes)):
            patcher = patch(f"asphalt.application.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # IGP-DI: I(05/2023) = 800 e I(07/2023) = 1000 → reajuste 1,25.
        self.indexes.table[6][month("2023-05")] = D("800")
        self.engine.prices.update(PRICES)
        self.transport_source = TransportSource()
        patcher = patch("input_values.structures.get_composition_source", return_value=self.transport_source)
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

    def configure(self, transport="5914374"):
        response = self.client.patch(self.url(), {"budget_bdi_id": self.link.pk, "transport_pv": transport},
                                     format="json")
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
        self.assertEqual(body["adjustment_index"]["name"], "IGP-DI")
        self.assertEqual(body["target_month"], "2023-07-01")

        cap, emulsion = body["products"]
        by_origin = {item["origin_id"]: item for item in cap["origins"]}
        refinery = by_origin[self.refinery.id]
        self.assertEqual(refinery["anp_month"], "2023-05-01")
        self.assertEqual(refinery["adjustment_factor"], "1.250000")
        self.assertEqual(refinery["adjusted_price"], "3750.0000")
        self.assertEqual(refinery["icms"], "18")
        self.assertEqual(refinery["price_with_taxes"], "5259.1463")
        self.assertEqual(refinery["freight"], "500.0000")
        self.assertEqual(refinery["freight_with_taxes"], "701.2195")
        self.assertEqual(refinery["delivered_price"], "5960.3658")

        distributor = by_origin[self.distributor.id]
        self.assertEqual(distributor["delivered_price"], "4475.3012")
        self.assertTrue(distributor["adopted"])
        self.assertEqual(cap["adopted_origin_id"], self.distributor.id)
        self.assertEqual(cap["adopted_price"], "4475.3012")

        # A refinaria não tem preço da emulsão em MG.
        emulsion_refinery = next(i for i in emulsion["origins"] if i["origin_id"] == self.refinery.id)
        self.assertIn("ANP não tem preço", emulsion_refinery["error"])
        self.assertEqual(emulsion["adopted_origin_id"], self.distributor.id)

    def test_transporte_dos_asfalticos_escolhido_no_orcamento(self):
        """O produto da ANP só tem o transporte escolhido no orçamento por via."""
        body = self.configure(transport="")
        cap = body["products"][0]
        self.assertIsNone(cap["adopted_origin_id"])
        refinery = next(item for item in cap["origins"] if item["origin_id"] == self.refinery.id)
        self.assertEqual(refinery["price_with_taxes"], "5259.1463")
        self.assertIsNone(refinery["delivered_price"])
        self.assertIn("escolha o transporte", refinery["error"])

        bad = self.client.patch(self.url(), {"transport_pv": "123"}, format="json")
        self.assertEqual(bad.status_code, 400)
        body = self.client.patch(self.url(), {"transport_pv": "5914374"}, format="json").json()
        self.assertEqual(body["config"]["transport_pv"], "5914374")
        self.assertEqual(body["transports"], [{"via": "PV", "code": "5914374", "description": "Caminhão tanque - PV"}])
        cap = body["products"][0]
        refinery = next(item for item in cap["origins"] if item["origin_id"] == self.refinery.id)
        # 500 km × 1,00 R$/t·km, produto em t.
        self.assertEqual(refinery["freight"], "500.0000")
        self.assertEqual(refinery["delivered_price"], "5960.3658")
        self.assertEqual(cap["adopted_origin_id"], self.distributor.id)
        self.assertEqual(self.transport_source.asked[0], ("5914374",))

        body = self.client.patch(self.url(), {"transport_pv": "5999999"}, format="json").json()
        self.assertTrue(any("5999999" in message for message in body["messages"]))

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
        self.assertEqual(materials["M0104"]["composition_price"], "3855.4217")
        self.assertEqual(materials["M9001"]["composition_price"], "3.8554")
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
        response = self.client.patch(self.url(), {"adjustment_index_id": 7, "destination": "Canteiro"},
                                     format="json")
        config = AsphaltBudgetConfig.objects.get(budget=self.budget)
        self.assertEqual((config.adjustment_index_id, config.destination), (7, "Canteiro"))
        self.assertEqual(response.json()["adjustment_index"]["name"], "INCC")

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
        self.assertIn("coordenadas da obra", " ".join(body["messages"]))

        # Obra em Belo Horizonte (Praça Sete): ~22 km em linha reta da REGAP.
        body = self.client.patch(self.url(), {
            "destination_latitude": "-19.919100", "destination_longitude": "-43.938600",
        }, format="json").json()
        self.assertEqual(body["config"]["route_factor"], "1.30")
        regap = next(item for item in body["origins"] if item["id"] == REFINERY.id)
        self.assertEqual((regap["kind"], regap["latitude"]), ("refinaria", "-19.977100"))
        self.assertEqual(regap["straight_km"], "17.6")
        self.assertEqual(regap["suggested_km"], "22.9")
        self.assertNotIn("coordenadas da obra", " ".join(body["messages"]))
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
    calculado (ANP reajustada + ICMS, sem BDI e frete), recalculado a cada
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
        # Sem rota: a origem de menor ANP + ICMS (GO: 3200 ÷ 0,83).
        self.assertEqual((cap["composition_price"], cap["composition_origin"]), ("3855.4217", "Distribuidora"))
        self.assertIsNone(cap["substitution"])
        body = self.configure()
        cap = body["materials"][0]
        # Com rota, a adotada (menor posto na obra); sem BDI e sem frete.
        self.assertEqual(cap["adopted_origin_id"], self.distributor.id)
        self.assertEqual(cap["composition_price"], "3855.4217")

    def test_substitui_e_o_calculo_usa_o_preco_recalculado(self):
        response = self.substitute()
        self.assertEqual(response.status_code, 201, response.content)
        row = response.json()
        self.assertEqual(
            (row["source"], row["code"], row["description"], row["sicro_unit"], row["value"]),
            ("ASPHALT", "CT-MA-001", "Cimento asfáltico CAP 50/70 (ANP + ICMS)", "t", None),
        )
        cap = self.client.get(self.url()).json()["materials"][0]
        self.assertEqual(cap["substitution"]["code"], "CT-MA-001")

        self.assertEqual(
            self.values()["M0104"],
            {"code": "M0104", "value": "3855.4217", "classification": None,
             "substitute_code": "CT-MA-001", "substitute_description": "Cimento asfáltico CAP 50/70 (ANP + ICMS)"},
        )
        # A ANP mudou: o cálculo seguinte já usa o preço novo.
        self.asphalt.prices_table["GO"][CAP_ANP] = AnpPrice(month("2023-07"), D("3320"), "GO")
        self.assertEqual(self.values()["M0104"]["value"], "4000.0000")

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

        self.configure()
        response = self.create()
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        created = body["created"]
        self.assertEqual((created["kind"], created["code"]), ("TRANSPORT", "PC-0001"))
        self.assertEqual(created["warnings"], [])

        transport, rows = self.structure("PC-0001")
        # Origem adotada (Distribuidora, 30 km em rodovia pavimentada); o nome não leva a origem.
        self.assertEqual(transport.description, "Transporte de Cimento asfáltico CAP 50/70")
        self.assertEqual((transport.unit, transport.production), ("t", D("1")))
        self.assertEqual(rows, [("AX", "5914374", "tkm", D("30"))])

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
        self.assertTrue(any("Substituir" in message for message in created["warnings"]))

        acquisition, rows = self.structure("PC-0002")
        self.assertEqual(acquisition.description, "Aquisição de Cimento asfáltico CAP 50/70")
        self.assertEqual((acquisition.unit, acquisition.production), ("t", D("1")))
        self.assertEqual(rows, [("MA", "M0104", "t", D("1"))])
        composition = acquisition_service.compositions.get()
        self.assertEqual((composition.composition_id, composition.budget_bdi_id), ("PC-0002", materials_bdi.pk))
        # O transporte continua no serviço dele.
        self.assertEqual(self.service.compositions.get().composition_id, "PC-0001")

        own = response.json()["materials"][0]["own_composition"]
        self.assertEqual((own["acquisition"]["code"], own["transport"]["code"]), ("PC-0002", "PC-0001"))

    def test_aquisicao_nao_precisa_de_frete(self):
        response = self.create(kind="ACQUISITION")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.structure("PC-0001")[0].description, "Aquisição de Cimento asfáltico CAP 50/70")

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
        self.assertEqual(rows, [("AX", "5914374", "tkm", D("40"))])
        self.assertEqual(transport.description, "Transporte de Cimento asfáltico CAP 50/70")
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
