from __future__ import annotations

from ner.domain.calculator import PluviometricStationInput


class StationProviderError(RuntimeError):
    """O cadastro das estações não pôde ser lido."""


class StationProviderPort:
    """Cadastro das estações pluviométricas (no pricebook-engine)."""

    def list_stations(self) -> list[PluviometricStationInput]:
        raise NotImplementedError
