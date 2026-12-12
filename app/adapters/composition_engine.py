from __future__ import annotations

from decimal import Decimal
import re
from os import getenv

import requests
from pydantic import BaseModel, ValidationError

from app.ports.composition_calculator import (
    CalculatedComposition,
    CompositionCalculatorPort,
    CompositionEngineAuthenticationError,
    CompositionEngineConfigurationError,
    CompositionEngineContractError,
    CompositionNotFoundError,
    CompositionProviderRequestError,
    CompositionProviderUnavailableError,
    CompositionOverridesUnsupportedError,
)


class _CompositionEngineResponse(BaseModel):
    composition_id: str
    reference_base_date: str
    unit_cost: Decimal


GATEWAY_PATH = "/api/integrations/composition-engine/calcular-composicao/"

# O gateway devolve 502 quando o composition-engine responde com erro, e
# põe o status de origem no detalhe: "A integração retornou HTTP 404: ...".
_UPSTREAM_STATUS = re.compile(r"retornou HTTP (\d{3})")


class CompositionEngineAdapter(CompositionCalculatorPort):
    """Calcula composições no composition-engine pelo gateway do manifold.

    O composition-engine só aceita o JWT interno emitido pelo manifold;
    por isso a chamada passa pela operação calcular-composicao, com o
    token de serviço do budget-engine (MANIFOLD_API_TOKEN).
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 130.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = (
            base_url
            if base_url is not None
            else getenv("MANIFOLD_API_BASE_URL", "")
        ).rstrip("/")

        self.token = (
            token
            if token is not None
            else getenv("MANIFOLD_API_TOKEN", "")
        )

        self.timeout = timeout
        self.session = session or requests.Session()

    def calculate(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        composition_id: str,
        reference_base_date: str,
        overrides: dict,
    ) -> CalculatedComposition:
        self._validate_configuration()

        if overrides:
            raise CompositionOverridesUnsupportedError(
                "O composition-engine atual ainda não possui "
                "contrato para aplicação de overrides."
            )

        payload = {
            "composition_code": composition_id,
            "source_file_uf": source_file_uf,
            "methodology": methodology,
            "type_system": type_system,
            "monetary_base_date": monetary_base_date,
            "reference_base_date": reference_base_date,
        }

        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.token}",
        }

        try:
            response = self.session.post(
                f"{self.base_url}{GATEWAY_PATH}",
                json=payload,
                headers=headers,
                timeout=self.timeout,
            )
        except requests.Timeout as exc:
            raise CompositionProviderUnavailableError(
                "Tempo limite excedido ao consultar o composition-engine."
            ) from exc
        except requests.RequestException as exc:
            raise CompositionProviderUnavailableError(
                "Não foi possível comunicar com o manifold-api."
            ) from exc

        status = response.status_code

        if status in {401, 403}:
            raise CompositionEngineAuthenticationError(
                "O manifold-api recusou o token de serviço do "
                f"budget-engine (HTTP {status})."
            )

        if status >= 400:
            status = self._upstream_status(response) or status

        if status == 404:
            # 404 cobre composição inexistente na data-base de referência
            # e insumo sem preço na data-base monetária; o detalhe diz qual.
            detail = self._upstream_detail(response)
            raise CompositionNotFoundError(
                f"Composição {composition_id} sem dados para o cálculo: {detail}"
                if detail
                else f"Composição não encontrada: {composition_id}"
            )

        if status in {400, 422}:
            raise CompositionProviderRequestError(
                "O composition-engine rejeitou os parâmetros da solicitação."
            )

        if status >= 400:
            raise CompositionProviderUnavailableError(
                f"composition-engine indisponível (HTTP {status})."
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise CompositionEngineContractError(
                "O composition-engine retornou JSON inválido."
            ) from exc

        try:
            result = _CompositionEngineResponse.model_validate(body)
        except ValidationError as exc:
            raise CompositionEngineContractError(
                "Resposta incompatível com o contrato do composition-engine."
            ) from exc

        return CalculatedComposition(
            composition_id=result.composition_id,
            reference_base_date=result.reference_base_date,
            unit_cost=result.unit_cost,
        )

    @staticmethod
    def _detail(response) -> str:
        try:
            body = response.json()
        except ValueError:
            return ""
        detail = body.get("detail") if isinstance(body, dict) else None
        return detail if isinstance(detail, str) else ""

    @classmethod
    def _upstream_status(cls, response) -> int | None:
        if response.status_code != 502:
            return None
        match = _UPSTREAM_STATUS.search(cls._detail(response))
        return int(match.group(1)) if match else None

    @classmethod
    def _upstream_detail(cls, response) -> str:
        """Detalhe do composition-engine, sem o prefixo do gateway."""
        detail = cls._detail(response)
        if _UPSTREAM_STATUS.search(detail) and ": " in detail:
            detail = detail.split(": ", 1)[1]
        return detail.rstrip(".")

    def _validate_configuration(self) -> None:
        if not self.base_url:
            raise CompositionEngineConfigurationError(
                "MANIFOLD_API_BASE_URL não configurada."
            )

        if not self.token:
            raise CompositionEngineConfigurationError(
                "MANIFOLD_API_TOKEN não configurada."
            )
