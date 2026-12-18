from decimal import Decimal

from annual_plans import domain


def test_inventario_vezes_esforco():
    # Exemplo da demonstração: 294,4 km × 0,01 = 2,944 km.
    work = domain.work_quantity(
        domain.Measurement(inventory_quantity=Decimal("294.4"), effort_level=Decimal("0.01")), ner=None
    )
    assert work.quantity == Decimal("2.9440")
    assert not work.missing_ner
    # Composição com fator 0,1 → 0,2944.
    assert domain.composition_quantity(work.quantity, Decimal("0.1")) == Decimal("0.2944")


def test_esforco_pelo_ner():
    measurement = domain.Measurement(inventory_quantity=Decimal("1500"), effort_source="NER")
    assert domain.work_quantity(measurement, ner=3).quantity == Decimal("4500.0000")
    missing = domain.work_quantity(measurement, ner=None)
    assert (missing.quantity, missing.missing_ner) == (Decimal("0.0000"), True)


def test_quantidade_direta_ignora_inventario():
    measurement = domain.Measurement(
        quantity_mode="DIRECT", inventory_quantity=Decimal("10"), effort_level=Decimal("2"), direct_quantity=Decimal("12")
    )
    assert domain.work_quantity(measurement, ner=5).quantity == Decimal("12.0000")


def test_dinheiro_em_centavos():
    assert domain.money(Decimal("0.2944"), Decimal("467.22")) == Decimal("137.55")
