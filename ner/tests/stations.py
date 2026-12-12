"""Estações de teste: o cadastro real fica no pricebook-engine."""

from decimal import Decimal
from unittest.mock import patch

from ner.domain.calculator import PluviometricStationInput


def station(i: int, *, nere="3.50", nd="0.025430") -> PluviometricStationInput:
    return PluviometricStationInput(
        code=f"ST{i}",
        name=f"Estação {i}",
        municipality="Brasília",
        state="DF",
        latitude=Decimal(f"-15.{i}00000"),
        longitude=Decimal("-47.900000"),
        nere=Decimal(nere),
        nd=Decimal(nd) if nd is not None else None,
    )


def use_stations(testcase, stations: list[PluviometricStationInput]) -> list[PluviometricStationInput]:
    """O adaptador do pricebook devolve esta lista (mude-a para mudar o cadastro)."""
    patcher = patch(
        "ner.adapters.pricebook_stations.PricebookStationAdapter.list_stations",
        autospec=True,
        side_effect=lambda self: list(stations),
    )
    patcher.start()
    testcase.addCleanup(patcher.stop)
    return stations
