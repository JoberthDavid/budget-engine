"""Fatores de transporte do composition-engine, pelo gateway do manifold."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ValidationError

from app.adapters.composition_engine import CompositionEngineAdapter
from app.ports.composition_calculator import CompositionEngineContractError
from transports.domain.report import TransportFactor

TRANSPORTS_GATEWAY_PATH = "/api/integrations/composition-engine/fatores-transporte-composicao/"


class _Factor(BaseModel):
    item_code: str
    item_description: str
    item_unit: str
    item_group: str | None = None
    via: str
    transport_code: str
    transport_description: str
    transport_unit: str
    factor: Decimal


class _Response(BaseModel):
    transports: list[_Factor]


class TransportFactorsAdapter(CompositionEngineAdapter):
    """O cálculo (preço dos transportes) vem do adaptador de composições."""

    def transport_factors(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        composition_id: str,
        reference_base_date: str,
    ) -> list[TransportFactor]:
        self._validate_configuration()

        body = self._get(
            TRANSPORTS_GATEWAY_PATH,
            composition_id=composition_id,
            params={
                "composition_code": composition_id,
                "source_file_uf": source_file_uf,
                "methodology": methodology,
                "type_system": type_system,
                "monetary_base_date": monetary_base_date,
                "reference_base_date": reference_base_date,
            },
        )

        try:
            result = _Response.model_validate(body)
        except ValidationError as exc:
            raise CompositionEngineContractError(
                "Resposta incompatível com o contrato do composition-engine."
            ) from exc

        return [TransportFactor(**item.model_dump()) for item in result.transports]
