from decimal import Decimal

import pytest

from app.application.abc_curve import build_composition_curve, classify
from app.domain.models import CalculatedBudget, CompositionResult, ServiceItemResult


def composition(code, total_cost, *, factor="1", unit_cost="1.00", total_price=None):
    return CompositionResult(
        composition_id=code,
        reference_base_date="2023-07-01",
        factor=Decimal(factor),
        unit_cost=Decimal(unit_cost),
        total_cost=Decimal(total_cost),
        total_price=Decimal(total_price) if total_price is not None else None,
    )


def service(code, quantity, *compositions):
    total = sum((c.total_cost for c in compositions), Decimal("0.00"))
    return ServiceItemResult(
        id=code,
        code=code,
        description=code,
        unit="m²",
        quantity=Decimal(quantity),
        unit_cost=Decimal("0"),
        total_cost=total,
        compositions=compositions,
    )


def budget(*services):
    return CalculatedBudget(
        id="1",
        project_id="1",
        source_file_uf="DF",
        methodology="SC",
        type_system="ON",
        monetary_base_date="2023-07-01",
        total_cost=sum((s.total_cost for s in services), Decimal("0.00")),
        services=services,
    )


def test_agrupa_a_mesma_composicao_de_servicos_diferentes():
    curve = build_composition_curve(
        budget(
            service("S1", "10", composition("C1", "100.00", factor="2"), composition("C2", "50.00")),
            service("S2", "5", composition("C1", "25.00", factor="0.5", total_price="30.00")),
        )
    )

    first = curve.items[0]
    assert first.composition_id == "C1"
    # 10 × 2 + 5 × 0,5
    assert first.quantity == Decimal("22.500000")
    assert first.total_cost == Decimal("125.00")
    # Sem BDI, o preço é o custo.
    assert first.total_price == Decimal("130.00")
    assert first.service_codes == ("S1", "S2")
    assert curve.total_cost == Decimal("175.00")
    assert curve.total_price == Decimal("180.00")


def test_ordena_pelo_custo_e_classifica_pelo_acumulado():
    curve = build_composition_curve(
        budget(
            service(
                "S1",
                "1",
                composition("C3", "5.00"),
                composition("C1", "70.00"),
                composition("C2", "10.00"),
                composition("C4", "10.00"),
                composition("C5", "5.00"),
            )
        )
    )

    assert [i.composition_id for i in curve.items] == ["C1", "C2", "C4", "C3", "C5"]
    assert [i.accumulated_participation for i in curve.items] == [
        Decimal("70.0000"),
        Decimal("80.0000"),
        Decimal("90.0000"),
        Decimal("95.0000"),
        Decimal("100.0000"),
    ]
    # A classe vai até o item que alcança o limite (acumulado antes dele < limite).
    assert [i.classification for i in curve.items] == ["A", "A", "B", "B", "C"]
    assert [(c.classification, c.count, c.participation) for c in curve.classes] == [
        ("A", 2, Decimal("80.0000")),
        ("B", 2, Decimal("15.0000")),
        ("C", 1, Decimal("5.0000")),
    ]
    assert [i.order for i in curve.items] == [1, 2, 3, 4, 5]


def test_empate_no_custo_ordena_pelo_codigo():
    curve = build_composition_curve(
        budget(service("S1", "1", composition("B", "10.00"), composition("A", "10.00")))
    )
    assert [i.composition_id for i in curve.items] == ["A", "B"]


def test_limites_configuraveis():
    curve = build_composition_curve(
        budget(service("S1", "1", composition("C1", "60.00"), composition("C2", "40.00"))),
        a_limit=Decimal("60"),
        b_limit=Decimal("90"),
    )
    assert [i.classification for i in curve.items] == ["A", "B"]


def test_composicao_dominante_e_classe_a():
    curve = build_composition_curve(
        budget(service("S1", "1", composition("C1", "99.00"), composition("C2", "1.00")))
    )
    assert [i.classification for i in curve.items] == ["A", "C"]


def test_orcamento_sem_composicoes():
    curve = build_composition_curve(budget(service("S1", "1")))
    assert curve.items == ()
    assert curve.total_cost == Decimal("0.00")
    assert [c.count for c in curve.classes] == [0, 0, 0]


@pytest.mark.parametrize("a_limit, b_limit", [("0", "50"), ("80", "80"), ("90", "80"), ("80", "101")])
def test_limites_invalidos(a_limit, b_limit):
    with pytest.raises(ValueError):
        build_composition_curve(budget(), a_limit=Decimal(a_limit), b_limit=Decimal(b_limit))


def test_classify():
    assert classify(Decimal("79.9999"), Decimal("80"), Decimal("95")) == "A"
    assert classify(Decimal("80"), Decimal("80"), Decimal("95")) == "B"
    assert classify(Decimal("95"), Decimal("80"), Decimal("95")) == "C"
