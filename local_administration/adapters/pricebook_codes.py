"""Quais códigos (mão de obra e equipamentos) têm preço no SICRO.

O manual de 2025 indica códigos que as tabelas antigas não têm; a tela
avisa e oferece os equivalentes.
"""

from __future__ import annotations

from quotations.adapters.pricebook_prices import _BATCH, _CONTRACT_ERRORS, GATEWAY_PATH, _PricebookReader
from quotations.domain.sicro import PricebookError


class PricebookCodesAdapter(_PricebookReader):
    what = "os códigos da administração local"

    def available(self, codes, *, uf: str, data_base: str, type_system: str) -> set[str]:
        found: set[str] = set()
        unique = sorted(set(codes))
        for start in range(0, len(unique), _BATCH):
            batch = unique[start:start + _BATCH]
            rows = self._rows(
                GATEWAY_PATH,
                {
                    "generic_item__in": ",".join(batch),
                    "source_file": data_base,
                    "source_file_uf": uf.upper(),
                    "type_system": type_system,
                    "limit": str(len(batch) * 4),
                },
            )
            try:
                found.update(str(row["generic_item"]) for row in rows)
            except _CONTRACT_ERRORS as exc:
                raise PricebookError("Resposta dos preços fora do contrato do pricebook-engine.") from exc
        return found
