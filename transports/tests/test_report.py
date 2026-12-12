from decimal import Decimal
from unittest import TestCase

from transports.domain.report import (
    CompositionInput,
    Route,
    ServiceInput,
    TransportFactor,
    build_report,
    embedded_unit_costs,
)


def tf(item, via, code, value, group="MA"):
    return TransportFactor(item, f"Item {item}", "t", group, via, code, f"T {code}", "tkm", Decimal(value))


SERVICE = ServiceInput(
    id=1,
    label=1,
    code="S1",
    description="Serviço",
    unit="m",
    quantity=Decimal("10"),
    compositions=(
        CompositionInput("C1", "2023-07-01", Decimal("1")),
        CompositionInput("C2", "2023-07-01", Decimal("0.5")),
    ),
)


class ReportTests(TestCase):
    def test_soma_composicoes_do_servico_e_separa_ferrovia(self):
        factors = {
            ("C1", "2023-07-01"): [tf("M1", "PV", "T-PV", "2"), tf("M1", "FO", "T-FO", "2")],
            ("C2", "2023-07-01"): [tf("M1", "PV", "T-PV", "4"), tf("4016096", "LN", "T-LN", "1", "AX")],
        }
        routes = {(1, "M1"): Route(km={"PV": Decimal("10"), "FO": Decimal("100")})}

        report = build_report([SERVICE], factors, routes)

        product, material = report.services[0].items
        self.assertEqual(product.item_code, "4016096")
        self.assertEqual(product.item_group, "AX")
        # C1 2 + C2 0,5 × 4 = 4 t/m na rodovia; ferrovia só em C1: 2 t/m.
        self.assertEqual([(t.via, t.factor) for t in material.transports],
                         [("PV", Decimal("4.000000")), ("FO", Decimal("2.000000"))])
        self.assertEqual(material.mass, Decimal("40.000000"))
        # 40 × 10 + 20 × 100 = 2400 t·km.
        self.assertEqual(material.momentum, Decimal("2400.000000"))
        self.assertEqual(material.dmt, Decimal("60.000"))
        self.assertEqual(product.dmt, Decimal("0.000"))
        self.assertEqual(product.momentum, Decimal("0"))

    def test_custo_embutido_ignora_transporte_sem_preco_ou_sem_distancia(self):
        factors = {
            ("C1", "2023-07-01"): [tf("M1", "LN", "T-LN", "2"), tf("M1", "PV", "T-PV", "2")],
            ("C2", "2023-07-01"): [tf("M2", "PV", "T-PV", "1")],
        }
        routes = {(1, "M1"): Route(km={"LN": Decimal("3"), "PV": Decimal("10")})}
        prices = {("T-PV", "2023-07-01"): Decimal("0.5")}

        costs = embedded_unit_costs(SERVICE, factors, routes, prices)

        self.assertEqual(costs, {
            ("C1", "2023-07-01"): Decimal("10.0000"),
            ("C2", "2023-07-01"): Decimal("0.0000"),
        })
