from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class BudgetBDIFactor:
    """BDI de um vínculo do orçamento, já calculado a partir das parcelas."""

    budget_bdi_id: str
    name: str
    # Preço de venda / custo direto: preço com BDI = custo × fator.
    pv_over_cd: Decimal
    # BDI sobre o custo direto, em % (fator - 1) × 100.
    bdi_over_cd: Decimal


class BDIProviderError(RuntimeError):
    """O BDI do vínculo não pôde ser usado."""


class BDINotFoundError(BDIProviderError):
    pass


class BDIProviderPort:
    """Porta para os BDIs do orçamento. O domínio não conhece o ORM."""

    def factor(self, *, budget_id: str | None, budget_bdi_id: str) -> BudgetBDIFactor:
        raise NotImplementedError
