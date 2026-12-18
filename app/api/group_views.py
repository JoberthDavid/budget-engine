"""UC-12: grupos de serviços do orçamento.

POST   budgets/<id>/service-groups   {"code": "01", "description": "...", "position": 1}
PATCH  service-groups/<id>           campos do grupo
DELETE service-groups/<id>           os serviços do grupo ficam sem grupo

Os serviços apontam para o grupo pelo group_id (POST/PATCH do serviço).
A estrutura é a mesma no orçamento e no PATO. Orçamento finalizado não
muda (409).
"""

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import HasBudgetContentScope
from app.api.budget_serializers import BudgetServiceGroupSerializer
from app.models import Budget, BudgetServiceGroup
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."


def _finalized():
    return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetContentScope])
def budget_service_groups(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    serializer = BudgetServiceGroupSerializer(data=request.data, context={"budget": budget})
    serializer.is_valid(raise_exception=True)
    group = serializer.save(budget=budget)
    return Response(BudgetServiceGroupSerializer(group).data, status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetContentScope])
def service_group_detail(request, group_id):
    group = get_object_or_404(BudgetServiceGroup.objects.select_related("budget"), pk=group_id)
    if group.budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if request.method == "DELETE":
        group.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    serializer = BudgetServiceGroupSerializer(
        group, data=request.data, partial=True, context={"budget": group.budget}
    )
    serializer.is_valid(raise_exception=True)
    return Response(BudgetServiceGroupSerializer(serializer.save()).data)
