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
