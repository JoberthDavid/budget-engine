"""Vínculo SICRO → ANP do orçamento."""

from __future__ import annotations

from decimal import Decimal

from app.models import Budget
from anp.models import BudgetAnpMaterial

# Preço da ANP em R$/t; quanto vale uma unidade do SICRO, em t.
UNIT_IN_TONS = {"t": Decimal("1"), "kg": Decimal("0.001")}


def get_anp_source():
    from anp.adapters import PricebookAnpAdapter

    return PricebookAnpAdapter()


def budget_links(budget: Budget) -> list[BudgetAnpMaterial]:
    return list(BudgetAnpMaterial.objects.filter(budget=budget).order_by("sicro_code"))


def unit_in_tons(unit: str) -> Decimal | None:
    return UNIT_IN_TONS.get((unit or "").strip().lower())


def substitution_description(anp_product_name: str) -> str:
    """Descrição do material que substitui o asfáltico do SICRO no orçamento:
    a descrição da ANP do produto vinculado."""
    return f"{anp_product_name} (ANP + ICMS + PIS + COFINS)"[:250]


def sync_substitution_descriptions(budget: Budget) -> None:
    """Põe a descrição da ANP vinculada nas substituições de material
    asfáltico do orçamento (depois de mudar os vínculos)."""
    from input_values.models import BudgetInputSubstitution

    names = {link.sicro_code: link.anp_product_name for link in budget_links(budget)}
    rows = BudgetInputSubstitution.objects.filter(budget=budget, source=BudgetInputSubstitution.Source.ASPHALT)
    for row in rows:
        name = names.get(row.sicro_code)
        if name and row.description != substitution_description(name):
            row.description = substitution_description(name)
            row.save(update_fields=["description"])
