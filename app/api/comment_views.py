"""Comentários de revisão do orçamento.

GET   budgets/<id>/comments?status=OPEN       lista (mais recentes primeiro)
POST  budgets/<id>/comments                   {"text", "service_id"?, "budget_composition_id"?}
PATCH budgets/<id>/comments/<comment_id>      {"status": "ACCEPTED" | "REJECTED" | "OPEN",
                                               "response"?}

O revisor comenta (escopo budgets:comments:create); o orçamentista aceita
ou recusa (budgets:comments:resolve). Quem não vê o projeto recebe 404
(security/access.py). O autor vem do JWT (user:<id> e email).
"""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.models import Budget, BudgetComment, BudgetComposition, BudgetService
from security.access import principal
from security.authentication import ManifoldJWTAuthentication


class HasBudgetCommentScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "POST": "budgets:comments:create",
        "PATCH": "budgets:comments:resolve",
    }


class CommentSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=5000)
    service_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    budget_composition_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class ResolveSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=BudgetComment.Status.choices)
    response = serializers.CharField(max_length=5000, required=False, allow_blank=True)


def _comment(comment: BudgetComment) -> dict:
    composition = comment.budget_composition
    return {
        "id": comment.id,
        "budget_id": comment.budget_id,
        "service_id": comment.service_id,
        "service_code": comment.service.code if comment.service else None,
        "budget_composition_id": comment.budget_composition_id,
        "composition_id": composition.composition_id if composition else None,
        "text": comment.text,
        "author_email": comment.author_email,
        "status": comment.status,
        "response": comment.response,
        "resolved_by_email": comment.resolved_by_email,
        "resolved_at": comment.resolved_at.isoformat() if comment.resolved_at else None,
        "created_at": comment.created_at.isoformat(),
    }


def _queryset():
    return BudgetComment.objects.select_related("service", "budget_composition")


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetCommentScope])
def budget_comments(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)

    if request.method == "GET":
        comments = _queryset().filter(budget=budget)
        wanted = request.query_params.get("status")
        if wanted:
            comments = comments.filter(status=wanted.upper())
        return Response([_comment(item) for item in comments])

    serializer = CommentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    service = None
    if data.get("service_id"):
        service = BudgetService.objects.filter(pk=data["service_id"], budget=budget).first()
        if service is None:
            return Response({"service_id": ["Serviço de outro orçamento."]}, status=status.HTTP_400_BAD_REQUEST)
    composition = None
    if data.get("budget_composition_id"):
        composition = BudgetComposition.objects.filter(pk=data["budget_composition_id"], budget=budget).first()
        if composition is None:
            return Response(
                {"budget_composition_id": ["Composição de outro orçamento."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        service = service or composition.service

    who = principal(request)
    comment = BudgetComment.objects.create(
        budget=budget,
        service=service,
        budget_composition=composition,
        text=data["text"].strip(),
        author_user_id=who.user_id,
        author_email=who.email,
    )
    return Response(_comment(comment), status=status.HTTP_201_CREATED)


@api_view(["PATCH"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetCommentScope])
def budget_comment_detail(request, budget_id, comment_id):
    comment = get_object_or_404(_queryset(), pk=comment_id, budget_id=budget_id)
    serializer = ResolveSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    comment.status = data["status"]
    if "response" in data:
        comment.response = data["response"].strip()
    if comment.status == BudgetComment.Status.OPEN:
        comment.resolved_by_email = ""
        comment.resolved_at = None
    else:
        comment.resolved_by_email = principal(request).email
        comment.resolved_at = timezone.now()
    comment.save()
    return Response(_comment(comment))
