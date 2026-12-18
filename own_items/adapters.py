"""O código existe no pricebook-engine (qualquer UF e data-base)?"""

from __future__ import annotations

from quotations.adapters.pricebook_prices import _PricebookReader

ITEMS_PATH = "/api/integrations/pricebook-engine/buscar-itens/"


class PricebookCodeAdapter(_PricebookReader):
    what = "os códigos do SICRO"

    def exists(self, code: str) -> bool:
        rows = self._rows(ITEMS_PATH, {"code": code, "limit": 1})
        return any(str(row.get("code", "")).upper() == code for row in rows)
