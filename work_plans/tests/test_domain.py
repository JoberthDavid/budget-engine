from decimal import Decimal

from django.test import SimpleTestCase

from work_plans.domain import Measurement, composition_quantity, work_quantity


def measurement(**extra):
    data = dict(
        quantity_mode="INVENTORY_X_EFFORT", inventory_quantity=Decimal("294.4"), effort_source="MANUAL",
        effort_level=Decimal("0.01"), direct_quantity=Decimal("0"),
    )
    return Measurement(**{**data, **extra})


class WorkQuantityTests(SimpleTestCase):
    def test_inventario_vezes_esforco_digitado(self):
        self.assertEqual(work_quantity(measurement(), None).quantity, Decimal("2.9440"))

    def test_esforco_pelo_ner_e_sem_ner(self):
        self.assertEqual(work_quantity(measurement(effort_source="NER"), 4).quantity, Decimal("1177.6000"))
        result = work_quantity(measurement(effort_source="NER"), None)
        self.assertEqual(result.quantity, Decimal("0.0000"))
        self.assertTrue(result.missing_ner)

    def test_quantidade_direta(self):
        result = work_quantity(measurement(quantity_mode="DIRECT", direct_quantity=Decimal("12.5")), 4)
        self.assertEqual(result.quantity, Decimal("12.5000"))

    def test_quantidade_da_composicao(self):
        self.assertEqual(composition_quantity(Decimal("2.944"), Decimal("0.5")), Decimal("1.4720"))
