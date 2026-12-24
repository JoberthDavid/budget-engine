from __future__ import annotations

from decimal import Decimal
import re
from os import getenv

import requests
from pydantic import BaseModel, ValidationError

from app.ports.composition_calculator import (
    CalculatedComposition,
    CompositionCalculatorPort,
    CompositionInputsPort,
    CompositionEngineAuthenticationError,
    CompositionEngineConfigurationError,
    CompositionEngineContractError,
    CompositionNotFoundError,
    CompositionProviderRequestError,
    CompositionProviderUnavailableError,
    CompositionOverridesUnsupportedError,
    ValuedComposition,
    ValuedInput,
)
from app.adapters.http_session import shared_session


class _CompositionEngineResponse(BaseModel):
    composition_id: str
    reference_base_date: str
    unit_cost: Decimal


class _ValuedInputResponse(BaseModel):
    group: str
    code: str
    description: str
    unit: str
    quantity: Decimal
    unit_price: Decimal | None = None
    productive_quantity: Decimal | None = None
    unproductive_quantity: Decimal | None = None
    productive_price: Decimal | None = None
    unproductive_price: Decimal | None = None
    total_cost: Decimal


class _CompositionInputsResponse(BaseModel):
    composition_id: str
    reference_base_date: str
    unit_cost: Decimal
    inputs_cost: Decimal
    fic_cost: Decimal
    unallocated_cost: Decimal
    inputs: list[_ValuedInputResponse]


class _BatchResultResponse(BaseModel):
    composition_id: str
    fit_percentage: Decimal
    unit_cost: Decimal | None = None
    error: str | None = None


class _BatchResponse(BaseModel):
    reference_base_date: str
    results: list[_BatchResultResponse]


GATEWAY_PATH = "/api/integrations/composition-engine/calcular-composicao/"
BATCH_GATEWAY_PATH = "/api/integrations/composition-engine/calcular-composicoes-lote/"
INPUTS_BATCH_GATEWAY_PATH = "/api/integrations/composition-engine/valorizar-insumos-composicoes-lote/"
INPUTS_GATEWAY_PATH = "/api/integrations/composition-engine/valorizar-insumos-composicao/"
DETAIL_GATEWAY_PATH = "/api/integrations/composition-engine/calcular-detalhe-composicao/"

# O gateway devolve 502 quando o composition-engine responde com erro, e
# põe o status de origem no detalhe: "A integração retornou HTTP 404: ...".
_UPSTREAM_STATUS = re.compile(r"retornou HTTP (\d{3})")


def _input_values_payload(input_values) -> dict:
    """Valores de insumo do orçamento (13, passo 1), no corpo do pedido.
    Sem eles, o pedido é o mesmo de antes."""
    if not input_values:
        return {}
    return {
        "input_values": [item.engine_data() for item in input_values]
    }


def _valued_composition(body) -> ValuedComposition:
    """Resposta do /inputs (avulsa ou um item do lote) → ValuedComposition."""
    try:
        result = _CompositionInputsResponse.model_validate(body)
    except ValidationError as exc:
        raise CompositionEngineContractError(
            "Resposta incompatível com o contrato do composition-engine."
        ) from exc

    return ValuedComposition(
        composition_id=result.composition_id,
        reference_base_date=result.reference_base_date,
        unit_cost=result.unit_cost,
        inputs_cost=result.inputs_cost,
        fic_cost=result.fic_cost,
        unallocated_cost=result.unallocated_cost,
        inputs=tuple(
            ValuedInput(**item.model_dump()) for item in result.inputs
        ),
    )


class CompositionEngineAdapter(CompositionCalculatorPort, CompositionInputsPort):
    """Calcula composições no composition-engine pelo gateway do manifold.

    O composition-engine só aceita o JWT interno emitido pelo manifold;
    por isso as chamadas passam pelas operações calcular-composicao e
    valorizar-insumos-composicao, com o token de serviço do budget-engine
    (MANIFOLD_API_TOKEN).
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
        self.session = session or shared_session()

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
        fit_percentage: Decimal = Decimal("0"),
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> CalculatedComposition:
        self._validate_configuration()

        if overrides:
            raise CompositionOverridesUnsupportedError(
                "O composition-engine atual ainda não possui "
                "contrato para aplicação de overrides."
            )

        body = self._post(
            GATEWAY_PATH,
            composition_id=composition_id,
            payload={
                "composition_code": composition_id,
                "source_file_uf": source_file_uf,
                "methodology": methodology,
                "type_system": type_system,
                "monetary_base_date": monetary_base_date,
                "reference_base_date": reference_base_date,
                # Só com FIT: sem ele, o pedido é o mesmo de antes do UC-9.
                **({"fit_percentage": str(fit_percentage)} if fit_percentage else {}),
                **_input_values_payload(input_values),
                **({"compositions": list(compositions)} if compositions else {}),
            },
        )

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

    # O caso de uso do cálculo usa calculate_many quando o calculador
    # declara que calcula em lote (os falsos dos testes não declaram).
    supports_batch = True

    def calculate_many(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        reference_base_date: str,
        items: list[tuple[str, Decimal]],
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> dict[tuple[str, Decimal], CalculatedComposition | Exception]:
        """Várias composições da mesma data-base de referência numa chamada.

        items: (código, FIT em fração). Devolve, por item, o mesmo
        CalculatedComposition do calculate() ou o erro que o calculate()
        levantaria (composição ou preço ausente). Erro do lote inteiro
        (gateway, contrato) sobe, e quem chamou volta ao calculate().
        """
        self._validate_configuration()

        body = self._post(
            BATCH_GATEWAY_PATH,
            composition_id=f"lote de {len(items)} composições",
            payload={
                "source_file_uf": source_file_uf,
                "methodology": methodology,
                "type_system": type_system,
                "monetary_base_date": monetary_base_date,
                "reference_base_date": reference_base_date,
                "items": [
                    {"composition_code": code, "fit_percentage": str(fit)}
                    for code, fit in items
                ],
                **_input_values_payload(input_values),
                **({"compositions": list(compositions)} if compositions else {}),
            },
        )

        try:
            result = _BatchResponse.model_validate(body)
        except ValidationError as exc:
            raise CompositionEngineContractError(
                "Resposta incompatível com o contrato do composition-engine."
            ) from exc

        calculated: dict[tuple[str, Decimal], CalculatedComposition | Exception] = {}
        for item in result.results:
            key = (item.composition_id, item.fit_percentage)
            if item.error is not None or item.unit_cost is None:
                # A mesma mensagem do 404 do calculate().
                calculated[key] = CompositionNotFoundError(
                    f"Composição {item.composition_id} sem dados para o cálculo: {item.error}"
                    if item.error
                    else f"Composição não encontrada: {item.composition_id}"
                )
                continue
            calculated[key] = CalculatedComposition(
                composition_id=item.composition_id,
                reference_base_date=result.reference_base_date,
                unit_cost=item.unit_cost,
            )
        return calculated

    def value_inputs(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        composition_id: str,
        reference_base_date: str,
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> ValuedComposition:
        self._validate_configuration()

        body = self._post(
            INPUTS_GATEWAY_PATH,
            composition_id=composition_id,
            payload={
                "composition_code": composition_id,
                "source_file_uf": source_file_uf,
                "methodology": methodology,
                "type_system": type_system,
                "monetary_base_date": monetary_base_date,
                "reference_base_date": reference_base_date,
                **_input_values_payload(input_values),
                **({"compositions": list(compositions)} if compositions else {}),
            },
        )

        return _valued_composition(body)

    def value_inputs_many(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        reference_base_date: str,
        codes: list[str],
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> dict[str, ValuedComposition | Exception]:
        """Insumos valorizados de várias composições da mesma data-base de
        referência numa chamada. Por código, o mesmo ValuedComposition do
        value_inputs() ou o erro que ele levantaria. Erro do lote inteiro
        sobe, e quem chamou volta ao value_inputs()."""
        self._validate_configuration()

        body = self._post(
            INPUTS_BATCH_GATEWAY_PATH,
            composition_id=f"lote de {len(codes)} composições",
            payload={
                "source_file_uf": source_file_uf,
                "methodology": methodology,
                "type_system": type_system,
                "monetary_base_date": monetary_base_date,
                "reference_base_date": reference_base_date,
                "codes": list(codes),
                **_input_values_payload(input_values),
                **({"compositions": list(compositions)} if compositions else {}),
            },
        )

        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise CompositionEngineContractError(
                "Resposta incompatível com o contrato do composition-engine."
            )

        valued: dict[str, ValuedComposition | Exception] = {}
        for item in results:
            code = str(item.get("composition_id", ""))
            if item.get("valuation") is None:
                detail = item.get("error")
                # A mesma mensagem do 404 do value_inputs().
                valued[code] = CompositionNotFoundError(
                    f"Composição {code} sem dados para o cálculo: {detail}"
                    if detail
                    else f"Composição não encontrada: {code}"
                )
                continue
            valued[code] = _valued_composition(item["valuation"])
        return valued

    def calculate_detail(
        self,
        *,
        source_file_uf: str,
        methodology: str,
        type_system: str,
        monetary_base_date: str,
        composition_id: str,
        reference_base_date: str,
        fit_percentage: Decimal = Decimal("0"),
        input_values: tuple = (),
        compositions: tuple = (),
    ) -> dict:
        """Marcha de cálculo da composição com as linhas (equipamentos, mão
        de obra, materiais e composições referenciadas), como a tela da
        composição. Devolve o JSON do composition-engine (relatórios)."""
        self._validate_configuration()

        body = self._post(
            DETAIL_GATEWAY_PATH,
            composition_id=composition_id,
            payload={
                "composition_code": composition_id,
                "source_file_uf": source_file_uf,
                "methodology": methodology,
                "type_system": type_system,
                "monetary_base_date": monetary_base_date,
                "reference_base_date": reference_base_date,
                **({"fit_percentage": str(fit_percentage)} if fit_percentage else {}),
                **_input_values_payload(input_values),
                **({"compositions": list(compositions)} if compositions else {}),
            },
        )
        if not isinstance(body, dict) or "detail" not in body or "costs" not in body:
            raise CompositionEngineContractError(
                "Resposta incompatível com o contrato do composition-engine."
            )
        return body

    def _post(self, path: str, *, composition_id: str, payload: dict):
        """POST pelo gateway; traduz os erros e devolve o JSON."""

        return self._send("post", path, composition_id=composition_id, json=payload)

    def _get(self, path: str, *, composition_id: str, params: dict):
        """GET pelo gateway (parâmetros na query); como o _post."""

        return self._send("get", path, composition_id=composition_id, params=params)

    def _send(self, method: str, path: str, *, composition_id: str, **kwargs):
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.token}",
        }

        try:
            response = getattr(self.session, method)(
                f"{self.base_url}{path}",
                headers=headers,
                timeout=self.timeout,
                **kwargs,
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
            return response.json()
        except ValueError as exc:
            raise CompositionEngineContractError(
                "O composition-engine retornou JSON inválido."
            ) from exc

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
