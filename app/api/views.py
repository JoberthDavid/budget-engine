from dataclasses import replace
from functools import lru_cache

from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.adapters.bdi_provider import DjangoBDIProvider
from app.adapters.composition_engine import CompositionEngineAdapter
from app.api.mappers import map_budget_calculation_request
from app.api.serializers import (
    BudgetCalculationRequestSerializer,
    BudgetCalculationResponseSerializer,
)
from app.application.calculate_budget import CalculateBudget
from app.models import Budget
from app.domain.models import ValidationIssue
from security.access import check_budget
from security.authentication import ManifoldJWTAuthentication
from security.permissions import HasScope


@lru_cache(maxsize=1)
def get_calculate_budget() -> CalculateBudget:
    from fit.application import fit_percentages
    from transports.application import EmbeddedTransportCosts

    return CalculateBudget(
        CompositionEngineAdapter(),
        DjangoBDIProvider(),
        transport_costs=EmbeddedTransportCosts.default(),
        fit_percentages=fit_percentages,
    )


def _or(value, default):
    return default if value is None else value


@api_view(["GET"])
def health(request):
    return Response({"status": "ok"})


class HasCalculateScope(HasScope):
    required_scope = "budgets:calculate"


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasCalculateScope])
def calculate_budget(request):
    # Orçamento gravado de outro usuário: 404, como nas demais rotas.
    if isinstance(request.data, dict):
        check_budget(request, request.data.get("budget_id"))

    request_serializer = BudgetCalculationRequestSerializer(
        data=request.data
    )
    request_serializer.is_valid(raise_exception=True)

    calculation_request = map_budget_calculation_request(
        request_serializer.validated_data
    )

    # UC-12: orçamento com quantidades dos planos deixa de fora (com aviso)
    # os serviços que nenhum plano mede.
    saved = (
        Budget.objects.filter(pk=calculation_request.budget_id).first()
        if str(calculation_request.budget_id or "").isdigit()
        else None
    )
    if saved is not None and saved.quantity_source == Budget.QuantitySource.WORK_PLANS:
        calculation_request = replace(calculation_request, skip_zero_quantity=True)
    # 13, passos 1 e 2: o orçamento gravado usa os valores de insumo e as
    # estruturas de composição dele.
    # 13, passo 3: finalizado não recalcula; devolve o resultado guardado.
    if saved is not None and saved.status == Budget.Status.FINALIZED:
        from input_values.finalization import stored, summary

        finalized = stored(saved)
        if finalized is not None and finalized.result:
            return Response({**finalized.result, "finalization": summary(finalized)})
    own_issues = []
    if saved is not None:
        from app.api.abc_views import budget_composition_structures
        from own_items.pricing import budget_engine_values

        engine_values = budget_engine_values(saved)
        own_issues = [
            ValidationIssue(
                code="OWN_ITEM_PRICE", severity="WARNING", entity="OwnItem", entity_id=code, message=message
            )
            for code, message in engine_values.issues
        ]
        calculation_request = replace(
            calculation_request,
            input_values=engine_values.values,
            composition_structures=budget_composition_structures(saved),
        )

    calculation_id, budget, issues = get_calculate_budget().execute(
        calculation_request
    )
    issues = [*own_issues, *issues]

    return Response(calculation_response_data(calculation_id, budget, issues))


def calculation_response_data(calculation_id, budget, issues) -> dict:
    """Resposta do cálculo (também usada pelo cálculo de um plano de trabalho)."""
    budget_data = None

    if budget is not None:
        budget_data = {
            "id": budget.id,
            "project_id": budget.project_id,
            "source_file_uf": budget.source_file_uf,
            "methodology": budget.methodology,
            "type_system": budget.type_system,
            "monetary_base_date": budget.monetary_base_date,
            "total_cost": budget.total_cost,
            "total_price": _or(budget.total_price, budget.total_cost),
            "total_bdi": _or(budget.total_bdi, 0),
            "services": [
                {
                    "id": service.id,
                    "code": service.code,
                    "description": service.description,
                    "unit": service.unit,
                    "quantity": service.quantity,
                    "unit_cost": service.unit_cost,
                    "total_cost": service.total_cost,
                    "unit_price": _or(service.unit_price, service.unit_cost),
                    "total_price": _or(service.total_price, service.total_cost),
                    "compositions": [
                        {
                            "composition_id": composition.composition_id,
                            "reference_base_date": composition.reference_base_date,
                            "factor": composition.factor,
                            "unit_cost": composition.unit_cost,
                            "total_cost": composition.total_cost,
                            "budget_bdi_id": composition.budget_bdi_id,
                            "bdi_percent": composition.bdi_percent,
                            "unit_price": _or(composition.unit_price, composition.unit_cost),
                            "total_price": _or(composition.total_price, composition.total_cost),
                            "transport_unit_cost": composition.transport_unit_cost,
                            "fit_percentage": composition.fit_percentage,
                        }
                        for composition in service.compositions
                    ],
                }
                for service in budget.services
            ],
        }

    return BudgetCalculationResponseSerializer(
        {
            "calculation_id": calculation_id,
            "budget": budget_data,
            "issues": [
                {
                    "code": issue.code,
                    "severity": issue.severity,
                    "entity": issue.entity,
                    "entity_id": issue.entity_id,
                    "message": issue.message,
                }
                for issue in issues
            ],
        }
    ).data


