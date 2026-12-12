"""Cálculo do BDI a partir das parcelas (BDIQuota).

É a mesma fórmula que a tela de BDI do eng-app usava (bdi-page,
computeResults), agora no budget-engine, para que o preço do orçamento
e a tela usem um só cálculo.

As parcelas que entram na fórmula são achadas pela descrição. As outras
aparecem no resultado com percentual zero:

    PV/CD = (1 + L + AC - Sm × L) / (1 - Sm - R - S - T)

    L   lucro                         AC  administração central
    R   riscos                        S   seguros e garantias contratuais
    Sm  Selic mensal = (1 + DF)^(1/12) - 1, com DF = despesas financeiras (a.a.)
    T   tributos = COFINS + PIS + ISS × (1 - dedução de materiais no ISS)

    BDI sobre o CD = (PV/CD - 1) × 100
    BDI sobre o PV = (1 - 1 / (PV/CD)) × 100

Os percentuais vêm como na tela (8 = 8 %).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

PROFIT = "LUCRO"
ADMINISTRATION = "ADMINISTRAÇÃO CENTRAL"
FINANCIAL = "DESPESAS FINANCEIRAS"
RISKS = "RISCOS"
INSURANCE = "SEGUROS E GARANTIAS CONTRATUAIS"
COFINS = "COFINS"
ISS = "ISS"
ISS_MATERIAL_DEDUCTION = "DEDUÇÃO DE MATERIAIS NO ISS"
PIS = "PIS"

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")

# Casas decimais do resultado: fator e percentuais.
FACTOR_PLACES = Decimal("0.000001")
PERCENT_PLACES = Decimal("0.0001")


class BDICalculationError(ValueError):
    """As parcelas não formam um BDI (denominador zero ou negativo)."""


@dataclass(frozen=True)
class QuotaResult:
    id: int | None
    group: str
    description: str
    parameter: Decimal
    pv_percent: Decimal
    cd_percent: Decimal


@dataclass(frozen=True)
class GroupResult:
    group: str
    pv_percent: Decimal
    cd_percent: Decimal


@dataclass(frozen=True)
class BDIResult:
    # Preço de venda / custo direto: o preço com BDI é o custo × este fator.
    pv_over_cd: Decimal
    bdi_over_cd: Decimal
    bdi_over_pv: Decimal
    quotas: tuple[QuotaResult, ...]
    groups: tuple[GroupResult, ...]
    total_pv_percent: Decimal
    total_cd_percent: Decimal

    def as_dict(self) -> dict[str, Any]:
        return {
            "pv_over_cd": self.pv_over_cd,
            "bdi_over_cd": self.bdi_over_cd,
            "bdi_over_pv": self.bdi_over_pv,
            "quotas": [
                {
                    "id": quota.id,
                    "group": quota.group,
                    "description": quota.description,
                    "parameter": quota.parameter,
                    "pv_percent": quota.pv_percent,
                    "cd_percent": quota.cd_percent,
                }
                for quota in self.quotas
            ],
            "groups": [
                {
                    "group": group.group,
                    "pv_percent": group.pv_percent,
                    "cd_percent": group.cd_percent,
                }
                for group in self.groups
            ],
            "total_pv_percent": self.total_pv_percent,
            "total_cd_percent": self.total_cd_percent,
        }


def _field(quota: Any, name: str, default: Any = None) -> Any:
    if isinstance(quota, dict):
        return quota.get(name, default)
    return getattr(quota, name, default)


def calculate_bdi(quotas: Iterable[Any]) -> BDIResult:
    """Calcula o BDI. Cada parcela é um BDIQuota ou um dict com os mesmos campos."""
    rows = [
        {
            "id": _field(quota, "id"),
            "group": (_field(quota, "group", "") or "").strip(),
            "description": (_field(quota, "description", "") or "").strip(),
            "parameter": Decimal(str(_field(quota, "percentage", 0) or 0)),
        }
        for quota in quotas
    ]

    def parameter(description: str) -> Decimal:
        for row in rows:
            if row["description"].upper() == description:
                return row["parameter"]
        return ZERO

    with localcontext() as context:
        context.prec = 34

        profit = parameter(PROFIT)
        administration = parameter(ADMINISTRATION)
        selic_annual = parameter(FINANCIAL)
        risks = parameter(RISKS)
        insurance = parameter(INSURANCE)
        cofins = parameter(COFINS)
        iss = parameter(ISS)
        iss_deduction = parameter(ISS_MATERIAL_DEDUCTION)
        pis = parameter(PIS)

        effective_iss = (iss / HUNDRED) * (ONE - iss_deduction / HUNDRED)
        taxes = cofins / HUNDRED + effective_iss + pis / HUNDRED
        monthly_selic = (ONE + selic_annual / HUNDRED) ** (ONE / Decimal(12)) - ONE

        numerator = ONE + profit / HUNDRED + administration / HUNDRED - monthly_selic * profit / HUNDRED
        denominator = ONE - monthly_selic - risks / HUNDRED - insurance / HUNDRED - taxes

        if denominator <= ZERO:
            raise BDICalculationError(
                "As parcelas do BDI somam 100 % ou mais do preço de venda "
                "(riscos, seguros, tributos e despesas financeiras)."
            )

        pv_over_cd = numerator / denominator
        finance_over_cd = monthly_selic * (pv_over_cd - profit / HUNDRED)

        percentages = {
            PROFIT: (profit / pv_over_cd, profit),
            ADMINISTRATION: (administration / pv_over_cd, administration),
            FINANCIAL: (finance_over_cd / pv_over_cd * HUNDRED, finance_over_cd * HUNDRED),
            RISKS: (risks, risks * pv_over_cd),
            INSURANCE: (insurance, insurance * pv_over_cd),
            COFINS: (cofins, cofins * pv_over_cd),
            ISS: (effective_iss * HUNDRED, effective_iss * HUNDRED * pv_over_cd),
            ISS_MATERIAL_DEDUCTION: (ZERO, ZERO),
            PIS: (pis, pis * pv_over_cd),
        }

        quota_results = []
        groups: dict[str, list[Decimal]] = {}

        for row in rows:
            pv, cd = percentages.get(row["description"].upper(), (ZERO, ZERO))
            quota_results.append(
                QuotaResult(
                    id=row["id"],
                    group=row["group"],
                    description=row["description"],
                    parameter=row["parameter"],
                    pv_percent=pv.quantize(PERCENT_PLACES),
                    cd_percent=cd.quantize(PERCENT_PLACES),
                )
            )
            if row["group"]:
                totals = groups.setdefault(row["group"], [ZERO, ZERO])
                totals[0] += pv
                totals[1] += cd

        return BDIResult(
            pv_over_cd=pv_over_cd.quantize(FACTOR_PLACES),
            bdi_over_cd=((pv_over_cd - ONE) * HUNDRED).quantize(PERCENT_PLACES),
            bdi_over_pv=((ONE - ONE / pv_over_cd) * HUNDRED).quantize(PERCENT_PLACES),
            quotas=tuple(quota_results),
            groups=tuple(
                GroupResult(group=name, pv_percent=pv.quantize(PERCENT_PLACES), cd_percent=cd.quantize(PERCENT_PLACES))
                for name, (pv, cd) in groups.items()
            ),
            total_pv_percent=sum((quota.pv_percent for quota in quota_results), ZERO),
            total_cd_percent=sum((quota.cd_percent for quota in quota_results), ZERO),
        )
