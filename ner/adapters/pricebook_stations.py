from __future__ import annotations

from decimal import Decimal, InvalidOperation
from os import getenv

import requests

from ner.domain.calculator import PluviometricStationInput
from ner.domain.station_provider import StationProviderError, StationProviderPort
from app.adapters.http_session import shared_session

GATEWAY_PATH = "/api/integrations/pricebook-engine/listar-estacoes-pluviometricas/"


def _decimal(value) -> Decimal | None:
    return None if value in (None, "") else Decimal(str(value))


class PricebookStationAdapter(StationProviderPort):
    """Lê as estações do pricebook-engine pelo gateway do manifold.

    Usa o token de serviço do budget-engine (MANIFOLD_API_TOKEN), o mesmo
    do cálculo das composições.
    """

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

    def list_stations(self) -> list[PluviometricStationInput]:
        if not self.base_url or not self.token:
            raise StationProviderError(
                "MANIFOLD_API_BASE_URL e MANIFOLD_API_TOKEN precisam estar configuradas "
                "para ler as estações do pricebook-engine."
            )

        try:
            response = self.session.get(
                f"{self.base_url}{GATEWAY_PATH}",
                headers={"Accept": "application/json", "Authorization": f"Bearer {self.token}"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise StationProviderError("Não foi possível consultar as estações no pricebook-engine.") from exc

        if response.status_code in (401, 403):
            raise StationProviderError(
                f"O manifold-api recusou o token de serviço do budget-engine (HTTP {response.status_code})."
            )
        if response.status_code >= 400:
            raise StationProviderError(f"Estações indisponíveis no pricebook-engine (HTTP {response.status_code}).")

        try:
            body = response.json()
            rows = body["results"] if isinstance(body, dict) else body
            return [
                PluviometricStationInput(
                    code=str(row["code"]),
                    name=row["name"],
                    municipality=row["municipality"],
                    state=row["state"],
                    latitude=Decimal(str(row["latitude"])),
                    longitude=Decimal(str(row["longitude"])),
                    nere=Decimal(str(row["nere"])),
                    nd=_decimal(row.get("nd")),
                )
                for row in rows
            ]
        except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
            raise StationProviderError("Resposta das estações fora do contrato do pricebook-engine.") from exc
