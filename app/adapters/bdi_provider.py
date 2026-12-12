from __future__ import annotations

from bdi.models import BudgetBDI
from bdi.services.bdi_calculation import BDICalculationError, calculate_bdi

from app.ports.bdi_provider import (
    BDINotFoundError,
    BDIProviderError,
    BDIProviderPort,
    BudgetBDIFactor,
)


class DjangoBDIProvider(BDIProviderPort):
    """Lê o vínculo (BudgetBDI) e calcula o BDI pelas parcelas atuais."""

    def factor(self, *, budget_id: str | None, budget_bdi_id: str) -> BudgetBDIFactor:
        try:
            link = (
                BudgetBDI.objects.select_related("bdi")
                .prefetch_related("bdi__quotas")
                .get(pk=int(budget_bdi_id))
            )
        except (BudgetBDI.DoesNotExist, ValueError, TypeError) as exc:
            raise BDINotFoundError(f"BDI do orçamento não encontrado: {budget_bdi_id}.") from exc

        if budget_id and str(link.budget_id) != str(budget_id):
            raise BDINotFoundError(f"O BDI {budget_bdi_id} não pertence ao orçamento {budget_id}.")

        try:
            result = calculate_bdi(link.bdi.quotas.all())
        except BDICalculationError as exc:
            raise BDIProviderError(f"BDI {link.bdi.name}: {exc}") from exc

        return BudgetBDIFactor(
            budget_bdi_id=str(link.pk),
            name=link.bdi.name,
            pv_over_cd=result.pv_over_cd,
            bdi_over_cd=result.bdi_over_cd,
        )
