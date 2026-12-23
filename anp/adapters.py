"""Leituras do pricebook-engine para o vínculo SICRO → ANP.

Pelo manifold-api, com o token de serviço do budget-engine: os produtos
asfálticos da ANP e os materiais asfálticos do SICRO (com o produto que o
pricebook-engine sugere para cada um).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from quotations.adapters.pricebook_prices import _CONTRACT_ERRORS, _PricebookReader
from quotations.domain.sicro import PricebookError

PREFIX = "/api/integrations/pricebook-engine"
PRODUCTS_PATH = f"{PREFIX}/buscar-produtos-asfalticos-anp/"
MATERIALS_PATH = f"{PREFIX}/buscar-materiais-asfalticos-sicro/"


@dataclass(frozen=True)
class AnpProduct:
    id: int
    name: str
    discontinued_after: date | None = None


@dataclass(frozen=True)
class SicroOption:
    """Material asfáltico do SICRO e o produto da ANP sugerido pelo pricebook-engine."""

    code: str
    description: str
    unit: str
    suggested_product_id: int | None = None
    suggested_product_name: str = ""


class PricebookAnpAdapter(_PricebookReader):
    what = "os produtos asfálticos da ANP"

    def products(self) -> list[AnpProduct]:
        rows = self._rows(PRODUCTS_PATH, {"limit": "500"})
        try:
            return sorted(
                (
                    AnpProduct(
                        id=int(row["id"]),
                        name=str(row["name"]),
                        discontinued_after=(
                            date.fromisoformat(row["discontinued_after"]) if row.get("discontinued_after") else None
                        ),
                    )
                    for row in rows
                ),
                key=lambda item: item.name,
            )
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta dos produtos asfálticos da ANP fora do contrato do pricebook-engine.") from exc

    def sicro_materials(self) -> list[SicroOption]:
        rows = self._rows(MATERIALS_PATH, {"limit": "500"})
        try:
            found = {
                str(row["sicro_code"]).upper(): SicroOption(
                    code=str(row["sicro_code"]).upper(),
                    description=row.get("sicro_description") or "",
                    unit=row.get("sicro_unit") or "",
                    suggested_product_id=int(row["product"]) if row.get("product") not in (None, "") else None,
                    suggested_product_name=row.get("anp_product") or "",
                )
                for row in rows
            }
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta dos materiais asfálticos fora do contrato do pricebook-engine.") from exc
        return sorted(found.values(), key=lambda item: item.code)
