"""Leituras do pricebook-engine para os materiais asfálticos (UC-11).

Pelo manifold-api, com o token de serviço do budget-engine (as mesmas
variáveis das cotações): refinarias e distribuidoras, materiais SICRO com
preço da ANP, preços ANP na unidade do SICRO e alíquotas de ICMS por UF.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from asphalt.domain import AnpPrice, OriginRecord
from quotations.adapters.pricebook_prices import _CONTRACT_ERRORS, _PricebookReader
from quotations.domain.sicro import PricebookError

PREFIX = "/api/integrations/pricebook-engine"
PRODUCTS_PATH = f"{PREFIX}/buscar-produtos-anp-asfalticos/"
PRICES_PATH = f"{PREFIX}/buscar-precos-asfalticos/"
ICMS_PATH = f"{PREFIX}/buscar-aliquotas-icms/"
ORIGINS_PATH = f"{PREFIX}/buscar-origens-asfalticas/"

# Meses para trás a procurar o último preço publicado.
LOOKBACK_MONTHS = 24
REGIONS = {
    "N": ("AC", "AM", "AP", "PA", "RO", "RR", "TO"),
    "NE": ("AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE"),
    "CO": ("DF", "GO", "MS", "MT"),
    "SE": ("ES", "MG", "RJ", "SP"),
    "S": ("PR", "RS", "SC"),
}
REGION_OF = {uf: region for region, ufs in REGIONS.items() for uf in ufs}


def months_back(target: date, months: int) -> date:
    index = target.year * 12 + target.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


class PricebookAsphaltAdapter(_PricebookReader):
    what = "os preços dos materiais asfálticos"

    def origins(self) -> list[OriginRecord]:
        """Todas as origens, ativas ou não (o orçamento mostra as inativas que já têm km)."""
        rows = self._rows(ORIGINS_PATH, {})
        try:
            return [
                OriginRecord(
                    id=int(row["id"]),
                    name=row["name"],
                    municipality=row.get("municipality") or "",
                    uf=str(row["uf"]).upper(),
                    product_ids=tuple(int(product_id) for product_id in row.get("product_ids") or []),
                    active=bool(row.get("active", True)),
                    kind=row.get("kind") or "",
                    latitude=_decimal_or_none(row.get("latitude")),
                    longitude=_decimal_or_none(row.get("longitude")),
                )
                for row in rows
            ]
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta das origens de materiais asfálticos fora do contrato do pricebook-engine.") from exc

    def products(self, search: str) -> list[dict]:
        """Produtos ANP encontrados pela descrição, usados para vínculo por orçamento."""
        rows = self._rows(PRODUCTS_PATH, {"name__icontains": search, "limit": "100"})
        try:
            return [{"id": int(row["id"]), "name": str(row["name"])} for row in rows]
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta dos produtos ANP fora do contrato do pricebook-engine.") from exc

    def icms(self) -> dict[str, Decimal | None]:
        rows = self._rows(ICMS_PATH, {})
        try:
            return {
                str(row["uf"]).upper(): (None if row.get("rate") in (None, "") else Decimal(str(row["rate"])))
                for row in rows
            }
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta das alíquotas de ICMS fora do contrato do pricebook-engine.") from exc

    def _latest(self, scope: str, locality: str, target: date) -> dict[int, AnpPrice]:
        rows = self._rows(
            PRICES_PATH,
            {
                "scope": scope,
                "locality": locality,
                "month_after": months_back(target, LOOKBACK_MONTHS).isoformat(),
                "month_before": target.replace(day=1).isoformat(),
                "limit": "1000",
            },
        )
        found: dict[int, AnpPrice] = {}
        try:
            for row in rows:
                if row.get("price") in (None, ""):
                    continue
                price = AnpPrice(
                    month=date.fromisoformat(row["month"]),
                    price=Decimal(str(row["price"])),
                    locality=f"{locality}" if scope == "UF" else f"região {locality}",
                )
                product_id = int(row["product"])
                if product_id not in found or price.month > found[product_id].month:
                    found[product_id] = price
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta dos preços da ANP fora do contrato do pricebook-engine.") from exc
        return found

    def prices(self, uf: str, target: date) -> dict[int, AnpPrice]:
        """Último preço de cada produto até o mês da data-base: na UF, ou
        na região da UF quando a ANP não publica a UF."""
        uf = uf.upper()
        found = self._latest("UF", uf, target)
        region = REGION_OF.get(uf)
        if region:
            for product_id, price in self._latest("RG", region, target).items():
                found.setdefault(product_id, price)
        return found


def _decimal_or_none(value):
    """Coordenada do pricebook (texto ou número); ausente = None."""
    if value in (None, ""):
        return None
    return Decimal(str(value))

