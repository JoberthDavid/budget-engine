"""NER vinculado ao orçamento (BudgetMowingWorkload).

O NER (número de roçadas por ano, DNIT 182/2018) fica como referência do
orçamento: a tela mostra o cálculo vinculado, e o usuário o usa na
quantidade dos serviços de roçada. O NER não muda nenhuma quantidade.

GET    budgets/<id>/ner   o vínculo, ou {"calculation": null}
PUT    budgets/<id>/ner   {"calculation_id": N}: vincula ou troca
DELETE budgets/<id>/ner   desvincula

Orçamento finalizado não muda (409), como o resto do orçamento.
"""

from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.models import Budget
from ner.api.serializers import NERCalculationResponseSerializer
from ner.models import BudgetMowingWorkload, MowingWorkloadCalculation
from security.authentication import ManifoldJWTAuthentication


class HasBudgetNERScope(_MethodScope):
    """Vincular ou desvincular o NER altera o orçamento."""

    method_scopes = {
        "GET": "budgets:budgets:read",
        "PUT": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }


class BudgetNERLinkSerializer(serializers.Serializer):
    calculation_id = serializers.IntegerField()

    def validate_calculation_id(self, value):
        if not MowingWorkloadCalculation.objects.filter(pk=value).exists():
            raise serializers.ValidationError("Cálculo de NER não encontrado.")
        return value


def _response(budget, workload):
    if workload is None:
        return Response({"budget_id": budget.pk, "calculation": None, "linked_at": None})

    calculation = (
        MowingWorkloadCalculation.objects.select_related("location")
        .prefetch_related("stations")
        .get(pk=workload.calculation_id)
    )

    return Response(
        {
            "budget_id": budget.pk,
            "calculation": NERCalculationResponseSerializer(calculation).data,
            "linked_at": workload.created_at,
        }
    )


def _sync_work_plans(budget):
    """UC-12: medições com esforço pelo NER mudam junto com o NER."""
    from work_plans.application import sync_budget_quantities

    sync_budget_quantities(budget)


@api_view(["GET", "PUT", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetNERScope])
def budget_ner(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    workload = BudgetMowingWorkload.objects.filter(budget=budget).first()

    if request.method == "GET":
        return _response(budget, workload)

    if budget.status == Budget.Status.FINALIZED:
        return Response(
            {"detail": "Orçamento finalizado não pode ser alterado."},
            status=status.HTTP_409_CONFLICT,
        )

    if request.method == "DELETE":
        if workload is not None:
            workload.delete()
            _sync_work_plans(budget)
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = BudgetNERLinkSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    calculation = MowingWorkloadCalculation.objects.get(pk=serializer.validated_data["calculation_id"])

    # O local é sempre o do cálculo (BudgetMowingWorkload.clean).
    workload, _ = BudgetMowingWorkload.objects.update_or_create(
        budget=budget,
        defaults={"calculation": calculation, "location_id": calculation.location_id},
    )
    # O local do NER é o ponto do canteiro de obras do orçamento (app.site).
    from app.site import set_site_point

    location = calculation.location
    set_site_point(budget, location.latitude, location.longitude, recalculate_ner=False)
    _sync_work_plans(budget)

    return _response(budget, workload)
