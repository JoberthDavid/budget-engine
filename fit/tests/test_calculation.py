"""Método DNIT 2017 (Gráfico 01) contra o exemplo de referência."""

from decimal import Decimal

import pytest

from fit.domain import calculation as fit

# BR-010/GO: SNV, VMD 2019, proporção (%) do trecho e FIT (%) do trecho.
EXAMPLE = [
    ("010BG00090", 3006, "2.25", "2.48"),
    ("010BG00095", 3349, "1.54", "3.14"),
    ("010BG00110", 3255, "10.13", "2.96"),
    ("010BG00120", 3255, "2.73", "2.96"),
    ("010BG00125", 2539, "12.60", "1.57"),
    ("010BG00130", 2540, "11.50", "1.58"),
    ("010BG00135", 2540, "0.71", "1.58"),
    ("010BG00140", 2918, "5.02", "2.31"),
    ("010BG00150", 2546, "24.41", "1.59"),
    ("010BG00160", 2412, "0.44", "1.33"),
    ("010BG00170", 2412, "28.68", "1.33"),
]

SETTINGS = fit.FitSettings(base_year=2019, target_year=2024)


def _example():
    # Extensões que dão as proporções da planilha (total ≈ 227,2 km).
    stretches = [
        fit.Stretch(snv, "", "", (Decimal(share) * Decimal("2.272")).quantize(Decimal("0.001")), vmd)
        for snv, vmd, share, _ in EXAMPLE
    ]
    centers = [
        fit.UrbanCenter("São Gabriel de Goiás", Decimal("1.5")),
        fit.UrbanCenter("São João d'Aliança", Decimal("2.8")),
        fit.UrbanCenter("Alto Paraíso de Goiás", Decimal("2.8")),
    ]
    return fit.calculate(SETTINGS, stretches, centers)


def test_reproduz_o_exemplo_da_planilha():
    result = _example()

    assert [line.proportion * 100 for line in result.stretches] == [
        Decimal(share) for _, _, share, _ in EXAMPLE
    ]
    assert [line.fit * 100 for line in result.stretches] == [Decimal(value) for *_, value in EXAMPLE]
    assert result.weighted_vmd == 3058
    assert result.weighted_fit == Decimal("0.0178")
    assert [center.interference for center in result.urban_centers] == [
        Decimal("0.0003"),
        Decimal("0.0006"),
        Decimal("0.0006"),
    ]
    assert result.urban_interference == Decimal("0.0015")
    assert result.fit == Decimal("0.0193")
    assert result.issues == ()


def test_vmd_projetado_com_crescimento_composto():
    assert fit.projected_vmd(3006, SETTINGS) == 3485
    assert fit.projected_vmd(2412, SETTINGS) == 2796
    assert fit.projected_vmd(2412, fit.FitSettings(base_year=2024, target_year=2024)) == 2412


def test_reta_do_grafico_e_zero_abaixo_de_2000():
    assert fit.fit_from_vmd(2600) == Decimal("0.0100")
    assert fit.fit_from_vmd(2000) == Decimal("0")
    assert fit.fit_from_vmd(1500) == Decimal("0")


def test_avisa_fora_do_intervalo_conferido():
    result = fit.calculate(
        fit.FitSettings(base_year=2024, target_year=2024),
        [fit.Stretch("A", "", "", Decimal("10"), 5000)],
    )

    assert result.fit == Decimal("0.0500")
    assert [issue.code for issue in result.issues] == ["FIT_CURVE_UNCHECKED"]


def test_sem_trechos_o_fit_e_zero():
    result = fit.calculate(SETTINGS, [])

    assert result.fit == Decimal("0")
    assert [issue.code for issue in result.issues] == ["FIT_WITHOUT_STRETCHES"]


def test_perimetro_urbano_maior_que_os_trechos_gera_aviso():
    result = fit.calculate(
        SETTINGS,
        [fit.Stretch("A", "", "", Decimal("2"), 3000)],
        [fit.UrbanCenter("Cidade", Decimal("3"))],
    )

    assert "FIT_URBAN_PERIMETER_EXCEEDS_STRETCHES" in [issue.code for issue in result.issues]


@pytest.mark.parametrize(
    "settings",
    [
        fit.FitSettings(method="OUTRO"),
        fit.FitSettings(base_year=2024, target_year=2019),
    ],
)
def test_parametros_invalidos(settings):
    with pytest.raises(ValueError):
        fit.calculate(settings, [])
