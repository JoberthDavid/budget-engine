"""FIT — fator de interferência do tráfego (UC-9).

Há duas formas de calcular o FIT. Esta é a primeira, a do Manual de Custos
de Infraestrutura de Transportes (DNIT), Anexo 01/2017, "Gráfico 01 —
Cálculo do FIT". A segunda forma, mais atual, ainda vai ser passada pelo
usuário: entra como outro valor em METHODS, com a sua própria função de
cálculo, e o orçamento escolhe o método (BudgetFit.method).

Método DNIT 2017 (Gráfico 01), reconstruído e conferido contra o exemplo
da planilha de referência (BR-010/GO, 11 trechos, FIT resultante 1,93%):

1. VMD projetado de cada trecho, do ano da contagem ao ano do orçamento:
       VMD = VMD da contagem × (1 + crescimento) ^ (ano alvo − ano base)
   (3% ao ano no exemplo; arredondado para veículos inteiros).
2. FIT do trecho, pela reta do Gráfico 01:
       FIT (%) = (VMD − 2.000) / 600, e 0 abaixo de 2.000 veículos.
   A reta foi conferida entre VMD 2.796 e 3.883 (o intervalo do exemplo);
   fora dele o cálculo avisa (FIT_CURVE_UNCHECKED).
3. Proporção do trecho = extensão do trecho / extensão total.
   FIT ponderado do trecho = proporção × FIT do trecho.
4. Interferência de cada centro urbano (0 a 5%; 5% no exemplo):
       (extensão do perímetro urbano / extensão total) × fator do centro.
5. FIT resultante = Σ FIT ponderado dos trechos + Σ interferências.

Como na planilha, cada valor de linha (proporção, FIT, FIT ponderado,
interferência) é arredondado em 2 casas percentuais (4 casas em fração)
antes de somar: é assim que o exemplo chega a 1,78% + 0,15% = 1,93%
(sem arredondar, daria 1,76% + 0,15%).

Tudo em fração: 0.0193 = 1,93%.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

METHOD_DNIT_2017 = "DNIT_2017_GRAFICO_01"

# A segunda forma (mais atual) entra aqui quando for definida.
METHODS = {
    METHOD_DNIT_2017: "DNIT — Anexo 01/2017, Gráfico 01",
}

DEFAULT_GROWTH_RATE = Decimal("0.03")

# Reta do Gráfico 01: FIT (%) = (VMD − 2.000) / 600.
CURVE_ORIGIN_VMD = Decimal("2000")
CURVE_VMD_PER_PERCENT = Decimal("600")
# Intervalo de VMD em que a reta foi conferida contra o exemplo.
CURVE_CHECKED_MIN = 2796
CURVE_CHECKED_MAX = 3883

# Interferência de cada centro urbano: de 0 a 5%.
URBAN_FACTOR_MAX = Decimal("0.05")
DEFAULT_URBAN_FACTOR = URBAN_FACTOR_MAX

# 2 casas percentuais = 4 casas em fração.
FRACTION = Decimal("0.0001")


def _fraction(value: Decimal) -> Decimal:
    return value.quantize(FRACTION, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Stretch:
    snv: str
    start: str
    end: str
    length_km: Decimal
    # VMD da contagem (no ano base).
    base_vmd: int


@dataclass(frozen=True)
class UrbanCenter:
    city: str
    perimeter_km: Decimal
    factor: Decimal = DEFAULT_URBAN_FACTOR


@dataclass(frozen=True)
class FitSettings:
    method: str = METHOD_DNIT_2017
    base_year: int = 2019
    target_year: int = 2019
    growth_rate: Decimal = DEFAULT_GROWTH_RATE


@dataclass(frozen=True)
class FitIssue:
    code: str
    severity: str
    entity_id: str
    message: str


@dataclass(frozen=True)
class StretchResult:
    stretch: Stretch
    projected_vmd: int
    proportion: Decimal
    fit: Decimal
    weighted_fit: Decimal


@dataclass(frozen=True)
class UrbanCenterResult:
    center: UrbanCenter
    proportion: Decimal
    interference: Decimal


@dataclass(frozen=True)
class FitResult:
    method: str
    total_km: Decimal
    weighted_vmd: int | None
    weighted_fit: Decimal
    urban_interference: Decimal
    fit: Decimal
    stretches: tuple[StretchResult, ...]
    urban_centers: tuple[UrbanCenterResult, ...]
    issues: tuple[FitIssue, ...]


def projected_vmd(base_vmd: int, settings: FitSettings) -> int:
    """VMD no ano alvo, com o crescimento anual composto."""
    years = settings.target_year - settings.base_year
    factor = (Decimal("1") + settings.growth_rate) ** years
    return int((Decimal(base_vmd) * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def fit_from_vmd(vmd: int) -> Decimal:
    """FIT do trecho pela reta do Gráfico 01 (fração, 4 casas)."""
    percent = (Decimal(vmd) - CURVE_ORIGIN_VMD) / CURVE_VMD_PER_PERCENT
    return _fraction(max(percent, Decimal("0")) / 100)


def calculate(
    settings: FitSettings,
    stretches: list[Stretch] | tuple[Stretch, ...],
    urban_centers: list[UrbanCenter] | tuple[UrbanCenter, ...] = (),
) -> FitResult:
    if settings.method not in METHODS:
        raise ValueError(f"Método de cálculo do FIT desconhecido: {settings.method}.")
    if settings.target_year < settings.base_year:
        raise ValueError("O ano alvo não pode ser anterior ao ano da contagem.")

    issues: list[FitIssue] = []
    total_km = sum((item.length_km for item in stretches), Decimal("0"))

    if not stretches or total_km <= 0:
        return FitResult(
            method=settings.method,
            total_km=total_km,
            weighted_vmd=None,
            weighted_fit=Decimal("0"),
            urban_interference=Decimal("0"),
            fit=Decimal("0"),
            stretches=(),
            urban_centers=(),
            issues=(
                FitIssue(
                    code="FIT_WITHOUT_STRETCHES",
                    severity="WARNING",
                    entity_id="",
                    message="Sem trechos com extensão: o FIT é 0.",
                ),
            ),
        )

    stretch_results = []
    weighted_vmd = Decimal("0")
    for item in stretches:
        vmd = projected_vmd(item.base_vmd, settings)
        proportion = _fraction(item.length_km / total_km)
        fit = fit_from_vmd(vmd)
        stretch_results.append(
            StretchResult(
                stretch=item,
                projected_vmd=vmd,
                proportion=proportion,
                fit=fit,
                weighted_fit=_fraction(proportion * fit),
            )
        )
        weighted_vmd += item.length_km / total_km * vmd
        if not CURVE_CHECKED_MIN <= vmd <= CURVE_CHECKED_MAX:
            issues.append(
                FitIssue(
                    code="FIT_CURVE_UNCHECKED",
                    severity="WARNING",
                    entity_id=item.snv,
                    message=(
                        f"Trecho {item.snv}: VMD {vmd} fora do intervalo em que a reta do "
                        f"Gráfico 01 foi conferida ({CURVE_CHECKED_MIN} a {CURVE_CHECKED_MAX}). "
                        "Confira o FIT do trecho no gráfico do manual."
                    ),
                )
            )

    center_results = []
    perimeter_km = Decimal("0")
    for center in urban_centers:
        proportion = _fraction(center.perimeter_km / total_km)
        center_results.append(
            UrbanCenterResult(
                center=center,
                proportion=proportion,
                interference=_fraction(proportion * center.factor),
            )
        )
        perimeter_km += center.perimeter_km

    if perimeter_km > total_km:
        issues.append(
            FitIssue(
                code="FIT_URBAN_PERIMETER_EXCEEDS_STRETCHES",
                severity="WARNING",
                entity_id="",
                message=(
                    f"Os perímetros urbanos somam {perimeter_km} km, mais que os "
                    f"{total_km} km dos trechos."
                ),
            )
        )

    weighted_fit = sum((item.weighted_fit for item in stretch_results), Decimal("0"))
    urban_interference = sum((item.interference for item in center_results), Decimal("0"))

    return FitResult(
        method=settings.method,
        total_km=total_km,
        weighted_vmd=int(weighted_vmd.quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
        weighted_fit=weighted_fit,
        urban_interference=urban_interference,
        fit=weighted_fit + urban_interference,
        stretches=tuple(stretch_results),
        urban_centers=tuple(center_results),
        issues=tuple(issues),
    )
