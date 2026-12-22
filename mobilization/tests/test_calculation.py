from decimal import Decimal as D

from django.test import SimpleTestCase

from mobilization.domain import calculation
from mobilization.domain.calculation import EquipmentInput, Route

SPEEDS = {"LN": D("15"), "RP": D("25"), "PV": D("40")}


def item(mode, **overrides):
    values = {
        "code": "E9524",
        "description": "Motoniveladora",
        "productive_price": D("300"),
        "unproductive_price": D("100"),
        "quantity": 1,
        "mode": mode,
        "transporter_code": "E9665",
        "transporter_price": D("374.0850"),
    }
    values.update(overrides)
    return EquipmentInput(**values)


class RouteTests(SimpleTestCase):
    def test_horas_de_ida_somam_cada_via(self):
        # 15/15 + 25/25 + 80/40 = 1 + 1 + 2 = 4 h.
        route = Route(km={"LN": D("15"), "RP": D("25"), "PV": D("80")}, speeds=SPEEDS)
        self.assertEqual(route.total_km, D("120"))
        self.assertEqual(route.one_way_hours, D("4.0000"))

    def test_sem_distancia_nao_divide(self):
        self.assertEqual(Route(km={}, speeds=SPEEDS).one_way_hours, D("0.0000"))


class EquipmentCostTests(SimpleTestCase):
    route = Route(km={"PV": D("80")}, speeds=SPEEDS, loading_hours=D("1"))  # ida 2 h

    def test_transportado_cobra_transportador_sem_somar_chi_do_equipamento(self):
        cost = calculation.equipment_cost(item(calculation.TRANSPORTED, quantity=2), self.route)
        # Transportador: 2 × 2 + 1 = 5 h; equipamento parado: 2 + 1 = 3 h.
        self.assertEqual(cost.transporter_hours, D("5.0000"))
        self.assertEqual(cost.equipment_hours, D("3.0000"))
        # Só o transportador entra no custo: 5 × 374,085 = 1.870,425 → 1.870,43.
        # O CHI do equipamento não é somado, embora as horas do equipamento sejam calculadas.
        self.assertEqual(cost.trip_cost, D("1870.43"))
        self.assertEqual(cost.mobilization_cost, D("3740.86"))
        self.assertEqual(cost.demobilization_cost, D("3740.86"))
        self.assertEqual(cost.total_cost, D("7481.72"))

    def test_por_meios_proprios_paga_so_a_ida_ao_chp(self):
        cost = calculation.equipment_cost(item(calculation.SELF_PROPELLED), self.route)
        self.assertEqual(cost.transporter_hours, D("0"))
        self.assertEqual(cost.equipment_hours, D("2.0000"))
        self.assertEqual(cost.trip_cost, D("600.00"))
        self.assertEqual(cost.total_cost, D("1200.00"))

    def test_fora_da_mobilizacao_ou_quantidade_zero_nao_custa(self):
        for case in (item(calculation.EXCLUDED), item(calculation.TRANSPORTED, quantity=0)):
            self.assertEqual(calculation.equipment_cost(case, self.route).total_cost, D("0"))

    def test_preco_faltando_deixa_o_custo_vazio(self):
        cost = calculation.equipment_cost(item(calculation.TRANSPORTED, transporter_price=None), self.route)
        self.assertIsNone(cost.total_cost)
        self.assertEqual(cost.missing_price, "CHP do transportador")
        cost = calculation.equipment_cost(item(calculation.SELF_PROPELLED, productive_price=None), self.route)
        self.assertEqual(cost.missing_price, "CHP do equipamento")

    def test_modo_padrao_pela_descricao(self):
        self.assertEqual(calculation.default_mode("Caminhão basculante 10 m³"), calculation.SELF_PROPELLED)
        self.assertEqual(calculation.default_mode("Veículo leve - 53 kW"), calculation.SELF_PROPELLED)
        self.assertEqual(calculation.default_mode("Escavadeira hidráulica"), calculation.TRANSPORTED)
