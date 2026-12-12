from decimal import Decimal

import pytest

from bdi.services.bdi_calculation import BDICalculationError, calculate_bdi

# Parcelas de um BDI completo; os valores esperados vêm da fórmula
# que a tela de BDI do eng-app usava (bdi-page, computeResults).
FULL = [
    {"id": 1, "group": "A", "description": "ADMINISTRAÇÃO CENTRAL", "percentage": "3.5"},
    {"id": 2, "group": "A", "description": "DESPESAS FINANCEIRAS", "percentage": "13.75"},
    {"id": 3, "group": "B", "description": "RISCOS", "percentage": "0.97"},
    {"id": 4, "group": "B", "description": "SEGUROS E GARANTIAS CONTRATUAIS", "percentage": "0.8"},
    {"id": 5, "group": "C", "description": "COFINS", "percentage": "3"},
    {"id": 6, "group": "C", "description": "ISS", "percentage": "5"},
    {"id": 7, "group": "C", "description": "DEDUÇÃO DE MATERIAIS NO ISS", "percentage": "40"},
    {"id": 8, "group": "C", "description": "PIS", "percentage": "0.65"},
    {"id": 9, "group": "D", "description": "LUCRO", "percentage": "7.4"},
]


def test_bdi_completo_igual_ao_da_tela():
    result = calculate_bdi(FULL)

    assert result.pv_over_cd == Decimal("1.224524")
    assert result.bdi_over_cd == Decimal("22.4524")
    assert result.bdi_over_pv == Decimal("18.3356")

    by_description = {quota.description: quota for quota in result.quotas}
    assert by_description["DESPESAS FINANCEIRAS"].pv_percent == Decimal("1.0142")
    assert by_description["LUCRO"].cd_percent == Decimal("7.4000")
    assert by_description["ISS"].pv_percent == Decimal("3.0000")
    assert by_description["DEDUÇÃO DE MATERIAIS NO ISS"].pv_percent == Decimal("0")


def test_totais_por_grupo_somam_o_bdi_sobre_o_pv():
    result = calculate_bdi(FULL)

    groups = {group.group: group for group in result.groups}
    assert list(groups) == ["A", "B", "C", "D"]
    assert groups["C"].pv_percent == Decimal("6.6500")
    assert abs(result.total_pv_percent - result.bdi_over_pv) < Decimal("0.001")
    assert abs(result.total_cd_percent - result.bdi_over_cd) < Decimal("0.001")


def test_so_lucro_e_administracao():
    result = calculate_bdi(
        [
            {"description": "ADMINISTRAÇÃO CENTRAL", "percentage": Decimal("3")},
            {"description": "LUCRO", "percentage": Decimal("8")},
        ]
    )

    assert result.pv_over_cd == Decimal("1.110000")
    assert result.bdi_over_cd == Decimal("11.0000")


def test_parcela_desconhecida_aparece_com_zero():
    result = calculate_bdi([{"description": "OUTRA", "percentage": "10", "group": "X"}])

    assert result.pv_over_cd == Decimal("1.000000")
    assert result.quotas[0].pv_percent == Decimal("0")


def test_parcelas_que_somam_o_preco_todo_sao_recusadas():
    with pytest.raises(BDICalculationError):
        calculate_bdi([{"description": "RISCOS", "percentage": "100"}])
