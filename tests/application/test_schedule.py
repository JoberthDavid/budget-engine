from datetime import date
from decimal import Decimal

import pytest

from app.application.schedule import (
    ScheduleError,
    ScheduleServiceRow,
    build_totals,
    distribute_value,
    even_distribution,
    schedule_months,
    validate_percentages,
)


def test_meses_atravessam_o_ano_com_rotulo_curto():
    months = schedule_months(date(2027, 11, 15), 3)
    assert [m.label for m in months] == ["NOV/27", "DEZ/27", "JAN/28"]
    assert months[0].date == date(2027, 11, 1)
    assert months[2].number == 3


def test_distribuicao_uniforme_fecha_100_no_ultimo_mes():
    values = even_distribution(24)
    assert values[0] == Decimal("4.1667")
    assert values[-1] == Decimal("4.1659")
    assert sum(values) == Decimal("100")


def test_percentuais_precisam_de_um_valor_por_mes():
    with pytest.raises(ScheduleError, match="precisa de 3 percentuais"):
        validate_percentages([Decimal("50"), Decimal("50")], 3, "1 (S1)")


def test_percentuais_precisam_somar_100():
    with pytest.raises(ScheduleError, match="somam 90 %"):
        validate_percentages([Decimal("40"), Decimal("50")], 2, "1 (S1)")


def test_percentual_negativo_e_recusado():
    with pytest.raises(ScheduleError, match="fora de 0 a 100"):
        validate_percentages([Decimal("-10"), Decimal("110")], 2, "1 (S1)")


def test_soma_aceita_folga_de_arredondamento():
    values = validate_percentages(["33.3333", "33.3333", "33.3333"], 3, "1 (S1)")
    assert values == (Decimal("33.3333"),) * 3


def test_valor_mensal_soma_exatamente_o_total():
    values = distribute_value(Decimal("100.00"), (Decimal("33.3333"),) * 3)
    assert values == (Decimal("33.33"), Decimal("33.33"), Decimal("33.34"))
    assert sum(values) == Decimal("100.00")


def test_sobra_vai_para_o_ultimo_mes_com_percentual():
    values = distribute_value(
        Decimal("10.00"),
        (Decimal("33.3333"), Decimal("33.3333"), Decimal("33.3334"), Decimal("0")),
    )
    assert values[3] == Decimal("0.00")
    assert sum(values) == Decimal("10.00")


def _row(values):
    return ScheduleServiceRow(
        service_id=1, code="S", description="", unit="m", quantity=Decimal("1"),
        total_value=sum(values), percentages=(), values=tuple(values),
    )


def test_totais_acumulados_terminam_em_100():
    rows = [
        _row([Decimal("60.00"), Decimal("40.00"), Decimal("0.00")]),
        _row([Decimal("0.00"), Decimal("50.00"), Decimal("50.00")]),
    ]
    totals = build_totals(rows, 3)
    assert totals.monthly_values == (Decimal("60.00"), Decimal("90.00"), Decimal("50.00"))
    assert totals.accumulated_values == (Decimal("60.00"), Decimal("150.00"), Decimal("200.00"))
    assert totals.accumulated_percentages == (
        Decimal("30.0000"), Decimal("75.0000"), Decimal("100.0000"),
    )
    assert totals.monthly_average == Decimal("66.67")
