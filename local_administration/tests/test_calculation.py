"""Dimensionamento pelo Manual de Custos, Vol. 07 (Tabela A2)."""

from decimal import Decimal

import pytest

from local_administration.domain import calculation as calc
from local_administration.domain import reference as ref

D = Decimal


def run(**changes):
    result = calc.calculate(calc.Inputs(**{"months": 12, "lane_km": D(200), "workers": D(30), **changes}))
    return result, {line.key: line for line in result.lines}


def test_km_de_faixa():
    assert calc.lane_km(D(100)) == 200
    assert calc.lane_km(D(100), D(10), D(5)) == 225
    assert calc.lane_km(D(100), D(10), D(5), D(321)) == 321
    assert calc.lane_km(None) is None


@pytest.mark.parametrize("lanes, expected", [("80", "1"), ("200", "1"), ("300", "1.5"), ("500", "2.5")])
def test_equacao_1_fracionada_com_minimo(lanes, expected):
    assert calc.linked_coefficient(D(lanes)) == D(expected)


def test_equipe_de_producao_e_veiculo_proporcionais():
    _, lines = run(lane_km=D(300))
    assert lines["linked.P9916"].quantity == D("1.5")
    assert lines["linked.P9875"].quantity == D(3)
    assert lines["linked.E9093"].quantity == D("1.5")
    # A parcela fixa e a manutenção do canteiro não têm coeficiente.
    assert lines["fixed.P9819"].quantity == D("0.25")
    assert lines["site.P9953"].quantity == D("0.10")


@pytest.mark.parametrize("people, expected", [
    ("100", 0), ("100.2", 1), ("101", 1), ("250", 1), ("251", 2), ("500", 2), ("501", None),
])
def test_tabela_22_grau_de_risco_3(people, expected):
    assert calc.safety_technicians(D(people)) == expected


def test_equacao_18_media_e_pico():
    # Fixa: 0,25 + 1 + 1 + 1 + 1 = 4,25; vinculada: 3.
    result, lines = run(workers=D(70))
    assert result.peak_workers == D("70") * D("1.33") + D("7.25")
    assert lines["safety.P9876"].quantity == 1
    result, lines = run(workers=D(70), workers_basis=calc.PEAK)
    assert result.peak_workers == D("77.25")
    assert lines["safety.P9876"].quantity == 0


def test_controle_tecnologico_e_manejo_florestal():
    result, lines = run(controls=(
        calc.Control("34.16", D(5000), D("2.44")),       # 12.200 t ÷ 6.100 t
        calc.Control("38.05", D(1000)),                  # 1.000 m × 0,00037
        calc.Control(ref.FORESTRY_FAMILY, D("1824.9"), D(1), D(10)),
    ))
    assert result.laboratory_teams == D("2.37")
    assert result.forestry_teams == 1
    assert lines["variable.P9833"].total == D("4.74")
    assert lines["variable.P9858"].total == D("2.37")
    assert lines["variable.P9947"].total == 1
    # A van segue as 182,49 h de cada equipe × mês.
    assert abs(lines["variable.E9131"].total - D("2.37") * D("182.49")) < D("0.00001")


def test_troca_pelo_equivalente_tira_o_motorista_mas_conta_a_pessoa():
    before, _ = run()
    result, lines = run(adjustments={"fixed.E9239": calc.Adjustment(substitute_code="E9134")})
    assert lines["fixed.E9239"].code == "E9134"
    assert lines["fixed.P9958"].driver_included and lines["fixed.P9958"].total == 0
    assert result.peak_workers == before.peak_workers
    codes = [row["code"] for row in calc.composition_rows(result)]
    assert "E9134" in codes and "E9239" not in codes and "P9958" not in codes


def test_linhas_da_composicao():
    result, _ = run()
    assert result.missing == []
    rows = {row["code"]: row for row in calc.composition_rows(result)}
    # 0,25 + 1 da parcela fixa e 1 da vinculada, em horas de 12 meses.
    assert rows["E9093"]["quantity"] == D("2.25") * D("182.49") * 12
    assert abs(rows["E9093"]["input_use"] * D("182.49") - 44) < D("0.001")
    assert rows["P9819"]["quantity"] == 3
    assert rows["P9875"]["quantity"] == 24
    assert (rows["E9524"]["quantity"], rows["E9524"]["input_use"]) == (66, 1)
    assert "P9858" not in rows and "P9876" not in rows


def test_ajuste_e_inclusao():
    result, lines = run(
        adjustments={"fixed.P9842": calc.Adjustment(D(2), "", "Dois turnos")},
        extras=(calc.Extra("P9827", D(2), "Canteiro isolado"),),
    )
    assert (lines["fixed.P9842"].reference_quantity, lines["fixed.P9842"].quantity) == (1, 2)
    assert lines["extra.P9827"].total == 24
    assert result.peak_workers == D(30) * D("1.33") + D("7.25") + 3


def test_o_que_falta():
    result, _ = run(months=None, lane_km=None, workers=None)
    assert len(result.missing) == 3
    result, _ = run(workers=D(600))
    assert "500" in result.missing[0]
    result, _ = run(workers=D(600), adjustments={"safety.P9876": calc.Adjustment(D(3), "", "NR 4")})
    assert result.missing == []


def test_tabelas_do_manual_sem_chave_repetida():
    assert len(ref.FAMILY_BY_KEY) == len(ref.FAMILIES) == 2 + 17 + 35 + 6 + 13 + 13 + 12 + 12 + 3 + 1
    assert len(ref.BY_KEY) == len(ref.LINES)
