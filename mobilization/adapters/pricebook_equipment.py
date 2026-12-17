"""Custos horários (CHP e CHI) de equipamentos SICRO no pricebook-engine.

buscar-valores-monetarios com group=EQ devolve uma linha por
classificação: PR (produtivo) e IM (improdutivo).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from quotations.adapters.pricebook_prices import _BATCH, _CONTRACT_ERRORS, GATEWAY_PATH, _PricebookReader
from quotations.domain.sicro import PricebookError


@dataclass(frozen=True)
class EquipmentPrice:
    code: str
    description: str
    productive_price: Decimal | None
    unproductive_price: Decimal | None


class PricebookEquipmentPriceAdapter(_PricebookReader):
    what = "os custos horários dos equipamentos"

    def prices(self, codes, *, uf: str, data_base: str, type_system: str) -> dict[str, EquipmentPrice]:
        found: dict[str, dict] = {}
        unique = sorted(set(codes))

        for start in range(0, len(unique), _BATCH):
            batch = unique[start:start + _BATCH]
            rows = self._rows(
                GATEWAY_PATH,
                {
                    "generic_item__in": ",".join(batch),
                    "group": "EQ",
                    "source_file": data_base,
                    "source_file_uf": uf.upper(),
                    "type_system": type_system,
                    "limit": str(len(batch) * 4),
                },
            )
            try:
                for row in rows:
                    code = str(row["generic_item"])
                    entry = found.setdefault(code, {"description": row.get("description") or ""})
                    classification = row["classification"]
                    if classification in ("PR", "IM"):
                        entry[classification] = Decimal(str(row["monetary_value"]))
            except _CONTRACT_ERRORS as exc:
                raise PricebookError("Resposta dos custos horários fora do contrato do pricebook-engine.") from exc

        return {
            code: EquipmentPrice(
                code=code,
                description=entry["description"],
                productive_price=entry.get("PR"),
                unproductive_price=entry.get("IM"),
            )
            for code, entry in found.items()
        }
