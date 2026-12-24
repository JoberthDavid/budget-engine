"""Leituras do pricebook-engine pelo gateway, para as cotações (UC-08).

- preços SICRO de materiais: buscar-valores-monetarios;
- índices de reajustamento: listar-indices-reajustamento e
  buscar-valores-indices;
- massa por unidade e composições de transporte dos materiais (frete da
  cotação posta na obra, UC-8b): buscar-massas-unitarias.

Usa o token de serviço do budget-engine (MANIFOLD_API_TOKEN), como o
cálculo e o NER.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from os import getenv

import requests

from quotations.domain.adjustment import AdjustmentIndexPort, IndexSeries
from quotations.domain.delivery import MaterialTransport, TransportOption
from quotations.domain.sicro import PricebookError, SicroPrice, SicroPricePort
from app.adapters.http_session import shared_session

GATEWAY_PATH = "/api/integrations/pricebook-engine/buscar-valores-monetarios/"
INDEX_SERIES_PATH = "/api/integrations/pricebook-engine/listar-indices-reajustamento/"
INDEX_VALUES_PATH = "/api/integrations/pricebook-engine/buscar-valores-indices/"
UNIT_MASS_PATH = "/api/integrations/pricebook-engine/buscar-massas-unitarias/"

# Códigos por consulta (cabe na URL com folga).
_BATCH = 50

_CONTRACT_ERRORS = (ValueError, KeyError, TypeError, InvalidOperation)


class _PricebookReader:
    what = "os dados"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else getenv("MANIFOLD_API_BASE_URL", "")).rstrip("/")
        self.token = token if token is not None else getenv("MANIFOLD_API_TOKEN", "")
        self.timeout = timeout
        self.session = session or shared_session()

    def _rows(self, path: str, params: dict) -> list[dict]:
        if not self.base_url or not self.token:
            raise PricebookError(
                "MANIFOLD_API_BASE_URL e MANIFOLD_API_TOKEN precisam estar configuradas "
                f"para ler {self.what} do pricebook-engine."
            )

        try:
            response = self.session.get(
                f"{self.base_url}{path}",
                params=params,
                headers={"Accept": "application/json", "Authorization": f"Bearer {self.token}"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise PricebookError(f"Não foi possível consultar {self.what} no pricebook-engine.") from exc

        if response.status_code in (401, 403):
            raise PricebookError(
                f"O manifold-api recusou o token de serviço do budget-engine (HTTP {response.status_code})."
            )
        if response.status_code >= 400:
            raise PricebookError(
                f"Não foi possível ler {self.what} no pricebook-engine (HTTP {response.status_code})."
            )

        try:
            body = response.json()
            return body["results"] if isinstance(body, dict) else body
        except _CONTRACT_ERRORS as exc:
            raise PricebookError(f"Resposta fora do contrato ao ler {self.what} do pricebook-engine.") from exc


class PricebookMaterialPriceAdapter(_PricebookReader, SicroPricePort):
    what = "os preços SICRO"

    def prices(self, codes, *, uf, data_base):
        found: dict[str, SicroPrice] = {}
        unique = sorted(set(codes))

        for start in range(0, len(unique), _BATCH):
            batch = unique[start:start + _BATCH]
            rows = self._prices(
                {
                    "generic_item__in": ",".join(batch),
                    "group": "MA",
                    "source_file": data_base,
                    "source_file_uf": uf.upper(),
                    "limit": str(len(batch) * 4),
                }
            )
            for price in rows:
                found.setdefault(price.code, price)

        return found

    def latest(self, code):
        rows = self._prices({"generic_item__in": code, "group": "MA", "limit": "200"})
        rows = [row for row in rows if row.code == code]
        return max(rows, key=lambda row: (row.data_base, row.uf), default=None)

    def _prices(self, params: dict) -> list[SicroPrice]:
        rows = self._rows(GATEWAY_PATH, params)
        try:
            return [
                SicroPrice(
                    code=str(row["generic_item"]),
                    description=row.get("description") or "",
                    unit=row.get("unit") or "",
                    unit_price=Decimal(str(row["monetary_value"])),
                    uf=str(row["source_file"]["uf"]).upper(),
                    data_base=str(row["source_file"]["data_base"]),
                )
                for row in rows
            ]
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta dos preços fora do contrato do pricebook-engine.") from exc


class PricebookAdjustmentIndexAdapter(_PricebookReader, AdjustmentIndexPort):
    what = "os índices de reajustamento"

    def series(self):
        rows = self._rows(INDEX_SERIES_PATH, {"limit": "500"})
        try:
            return [
                IndexSeries(
                    id=int(row["id"]),
                    name=row["name"],
                    base_date=date.fromisoformat(row["base_date"]),
                    discontinued_after=(
                        date.fromisoformat(row["discontinued_after"]) if row.get("discontinued_after") else None
                    ),
                )
                for row in rows
            ]
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta das séries de índices fora do contrato do pricebook-engine.") from exc

    def values(self, index_id, months):
        if not months:
            return {}
        rows = self._rows(
            INDEX_VALUES_PATH,
            {
                "index": str(index_id),
                "month__in": ",".join(month.isoformat() for month in sorted(set(months))),
                "limit": str(len(months) + 10),
            },
        )
        try:
            return {
                date.fromisoformat(row["month"]): Decimal(str(row["value"]))
                for row in rows
                if int(row["index"]) == int(index_id)
            }
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta dos valores de índices fora do contrato do pricebook-engine.") from exc


class PricebookUnitMassAdapter(_PricebookReader):
    what = "as massas por unidade dos materiais"

    def materials(self, codes, *, data_base: str) -> dict[str, MaterialTransport]:
        """Massa por unidade e transportes de cada material no analítico da
        data-base (ou no mais próximo que o tenha); quem não tem transporte
        no SICRO não vem."""
        found: dict[str, MaterialTransport] = {}
        unique = sorted({code for code in codes if code})
        for start in range(0, len(unique), _BATCH):
            batch = unique[start:start + _BATCH]
            rows = self._rows(UNIT_MASS_PATH, {"code__in": ",".join(batch), "data_base": data_base})
            try:
                for row in rows:
                    transports = {
                        str(option["via"]): TransportOption(
                            via=str(option["via"]),
                            code=str(option["code"]),
                            description=option.get("description") or "",
                            unit=option.get("unit") or "",
                        )
                        for option in row.get("transports") or []
                    }
                    found[str(row["code"])] = MaterialTransport(
                        code=str(row["code"]),
                        unit=row.get("unit") or "",
                        mass_per_unit=Decimal(str(row["mass_per_unit"])),
                        data_base=str(row["data_base"]),
                        substituted=bool(row.get("substituted")),
                        transports=transports,
                    )
            except _CONTRACT_ERRORS as exc:
                raise PricebookError("Resposta das massas por unidade fora do contrato do pricebook-engine.") from exc
        return found
