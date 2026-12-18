"""Fatores de transporte do composition-engine, pelo gateway do manifold."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ValidationError

from app.adapters.composition_engine import CompositionEngineAdapter
from app.ports.composition_calculator import CompositionEngineContractError
from transports.domain.report import TransportFactor

TRANSPORTS_GATEWAY_PATH = "/api/integrations/composition-engine/fatores-transporte-composicao/"
# UC-19, passo 3: os mesmos fatores com as estruturas do orçamento no corpo.
STRUCTURES_GATEWAY_PATH = "/api/integrations/composition-engine/fatores-transporte-composicao-orcamento/"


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
        compositions: tuple = (),
    ) -> list[TransportFactor]:
        """Fatores da composição; com compositions (estruturas do orçamento
        e composições próprias), elas valem no lugar das do SICRO."""
        self._validate_configuration()

        params = {
            "composition_code": composition_id,
            "source_file_uf": source_file_uf,
            "methodology": methodology,
            "type_system": type_system,
            "monetary_base_date": monetary_base_date,
            "reference_base_date": reference_base_date,
        }
        if compositions:
            body = self._post(
                STRUCTURES_GATEWAY_PATH,
                composition_id=composition_id,
                payload={**params, "compositions": list(compositions)},
            )
        else:
            body = self._get(TRANSPORTS_GATEWAY_PATH, composition_id=composition_id, params=params)

        try:
            result = _Response.model_validate(body)
        except ValidationError as exc:
            raise CompositionEngineContractError(
                "Resposta incompatível com o contrato do composition-engine."
            ) from exc

        return [TransportFactor(**item.model_dump()) for item in result.transports]
