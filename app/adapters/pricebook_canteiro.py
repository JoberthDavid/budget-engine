"""Catálogo de instalações de referência do canteiro no pricebook-engine.

listar-instalacoes-canteiro devolve as instalações ativas de uma natureza,
cada uma com o tipo de contêiner e a área unitária. A gravação do canteiro
usa este catálogo como fonte dos dados de cada instalação: do cliente só
vale a quantidade.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from quotations.adapters.pricebook_prices import _CONTRACT_ERRORS, _PricebookReader
from quotations.domain.sicro import PricebookError

INSTALLATIONS_PATH = "/api/integrations/pricebook-engine/listar-instalacoes-canteiro/"

# O catálogo tem poucas dezenas de linhas por natureza.
_LIMIT = 500


@dataclass(frozen=True)
class InstallationReference:
    id: int
    code: str
    name: str
    container_code: str
    container_description: str
    unit_area_m2: Decimal
    position: int


class PricebookCanteiroCatalogAdapter(_PricebookReader):
    what = "as instalações de referência do canteiro"

    def installations(self, nature: str) -> dict[int, InstallationReference]:
        rows = self._rows(INSTALLATIONS_PATH, {"nature": nature, "limit": str(_LIMIT)})
        try:
            references = [
                InstallationReference(
                    id=int(row["id"]),
                    code=str(row["code"]),
                    name=str(row["name"]),
                    container_code=str(row["container_code"]),
                    container_description=str(row["container_description"]),
                    unit_area_m2=Decimal(str(row["unit_area_m2"])),
                    position=int(row["position"]),
                )
                for row in rows
            ]
        except _CONTRACT_ERRORS as exc:
            raise PricebookError(
                "Resposta das instalações do canteiro fora do contrato do pricebook-engine."
            ) from exc
        return {reference.id: reference for reference in references}
