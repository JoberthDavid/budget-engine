"""Leituras do pricebook-engine para os materiais asfálticos (UC-11).

Pelo manifold-api, com o token de serviço do budget-engine (as mesmas
variáveis das cotações): refinarias e distribuidoras, preços da ANP por
produto (R$/kg, convertidos para R$/t) e alíquotas de ICMS por UF.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from asphalt.domain import AnpPrice, OriginRecord
from quotations.adapters.pricebook_prices import _CONTRACT_ERRORS, _PricebookReader
from quotations.domain.sicro import PricebookError

PREFIX = "/api/integrations/pricebook-engine"
PRICES_PATH = f"{PREFIX}/buscar-precos-asfalticos-anp/"
ICMS_PATH = f"{PREFIX}/buscar-aliquotas-icms-interestaduais/"
ORIGINS_PATH = f"{PREFIX}/buscar-origens-asfalticas/"

# A ANP publica em R$/kg; o cálculo é em R$/t.
KG_PER_TON = Decimal("1000")
PRICE = Decimal("0.0001")
# Meses para trás a procurar o último preço publicado.
LOOKBACK_MONTHS = 24
# Linhas por página na consulta de várias localidades.
PAGE = 1000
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
                    material_codes=tuple(str(code).upper() for code in row.get("material_codes") or []),
                    active=bool(row.get("active", True)),
                    kind=row.get("kind") or "",
                    latitude=_decimal_or_none(row.get("latitude")),
                    longitude=_decimal_or_none(row.get("longitude")),
                )
                for row in rows
            ]
        except _CONTRACT_ERRORS as exc:
            raise PricebookError("Resposta das origens de materiais asfálticos fora do contrato do pricebook-engine.") from exc

    def icms_graph(self) -> dict[tuple[str, str], Decimal | None]:
        """Grafo do ICMS: {(UF de origem, UF de destino): alíquota (%)}."""
        rows = self._rows(ICMS_PATH, {})
        try:
            return {
                (str(row["origin_uf"]).upper(), str(row["destination_uf"]).upper()): (
                    None if row.get("rate") in (None, "") else Decimal(str(row["rate"]))
                )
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
        for row in rows:
            _keep_latest(found, row, scope, locality)
        return found

    def _latest_many(self, scope: str, localities: list[str], target: date) -> dict[str, dict[int, AnpPrice]]:
        """O _latest de várias localidades numa consulta (locality__in),
        página a página."""
        found: dict[str, dict[int, AnpPrice]] = {locality: {} for locality in localities}
        offset = 0
        while True:
            rows = self._rows(
                PRICES_PATH,
                {
                    "scope": scope,
                    "locality__in": ",".join(localities),
                    "month_after": months_back(target, LOOKBACK_MONTHS).isoformat(),
                    "month_before": target.replace(day=1).isoformat(),
                    "limit": str(PAGE),
                    "offset": str(offset),
                },
            )
            for row in rows:
                locality = str(row.get("locality", "")).upper()
                if locality in found:
                    _keep_latest(found[locality], row, scope, locality)
            if len(rows) < PAGE:
                return found
            offset += PAGE

    def prices_many(self, ufs: list[str], target: date) -> dict[str, dict[int, AnpPrice]]:
        """O prices() de várias UFs com duas consultas (as UFs e as regiões
        delas), em vez de duas por UF."""
        ufs = sorted({uf.upper() for uf in ufs})
        if not ufs:
            return {}
        by_uf = self._latest_many("UF", ufs, target)
        regions = sorted({REGION_OF[uf] for uf in ufs if uf in REGION_OF})
        by_region = self._latest_many("RG", regions, target) if regions else {}
        for uf in ufs:
            for code, price in by_region.get(REGION_OF.get(uf, ""), {}).items():
                by_uf[uf].setdefault(code, price)
        return by_uf

    def prices(self, uf: str, target: date) -> dict[int, AnpPrice]:
        """Último preço (R$/t) de cada produto da ANP (id) até o mês da
        data-base: na UF, ou na região da UF quando a ANP não publica a UF."""
        uf = uf.upper()
        found = self._latest("UF", uf, target)
        region = REGION_OF.get(uf)
        if region:
            for code, price in self._latest("RG", region, target).items():
                found.setdefault(code, price)
        return found


def _keep_latest(found: dict[int, AnpPrice], row: dict, scope: str, locality: str) -> None:
    """Guarda o preço da linha se for o mais recente do produto."""
    try:
        if row.get("price") in (None, ""):
            return
        price = AnpPrice(
            month=date.fromisoformat(row["month"]),
            price=(Decimal(str(row["price"])) * KG_PER_TON).quantize(PRICE),
            locality=f"{locality}" if scope == "UF" else f"região {locality}",
        )
        code = int(row["product"])
    except _CONTRACT_ERRORS as exc:
        raise PricebookError("Resposta dos preços da ANP fora do contrato do pricebook-engine.") from exc
    if code not in found or price.month > found[code].month:
        found[code] = price


def _decimal_or_none(value):
    """Coordenada do pricebook (texto ou número); ausente = None."""
    if value in (None, ""):
        return None
    return Decimal(str(value))

