"""Vínculo dos materiais asfálticos do SICRO com os produtos da ANP.

GET budgets/<id>/anp-materials   os materiais asfálticos do SICRO (pricebook-engine)
                                 com o produto da ANP vinculado no orçamento e o
                                 sugerido pelo pricebook-engine, e os produtos da ANP
PUT budgets/<id>/anp-materials   {"materials": [{"sicro_code": "M0104", "anp_product_id": 3}, ...]}
                                 substitui os vínculos do orçamento: o material fora
                                 da lista, ou com anp_product_id null, fica sem vínculo

O vínculo é do usuário; a sugestão do pricebook-engine não entra no cálculo.
Orçamento finalizado não muda (409).
"""

from __future__ import annotations

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from anp import application
from anp.models import BudgetAnpMaterial
from app.api.budget_permissions import _MethodScope
from app.models import Budget
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication


class HasBudgetAnpScope(_MethodScope):
    method_scopes = {"GET": "budgets:budgets:read", "PUT": "budgets:budgets:update"}


class LinkSerializer(serializers.Serializer):
    sicro_code = serializers.CharField(max_length=20)
    anp_product_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)


class LinksSerializer(serializers.Serializer):
    materials = LinkSerializer(many=True)


def _date(value):
    return None if value is None else value.isoformat()


def _data(budget: Budget, extra_messages: list[str] | None = None) -> dict:
    source = application.get_anp_source()
    messages = list(extra_messages or [])
    try:
        options = source.sicro_materials()
    except PricebookError as exc:
        options, messages = [], [*messages, str(exc)]
    try:
        products = source.products()
    except PricebookError as exc:
        products, messages = [], [*messages, str(exc)]
    links = {link.sicro_code: link for link in application.budget_links(budget)}
    names = {product.id: product.name for product in products}

    rows = []
    for option in options:
        link = links.pop(option.code, None)
        rows.append({
            "sicro_code": option.code,
            "sicro_description": option.description,
            "sicro_unit": option.unit,
            "anp_product_id": link.anp_product_id if link else None,
            "anp_product_name": (names.get(link.anp_product_id) or link.anp_product_name) if link else None,
            "suggested_product_id": option.suggested_product_id,
            "suggested_product_name": option.suggested_product_name,
        })
    # Vínculo de material que saiu do pricebook-engine: continua valendo.
    for link in links.values():
        rows.append({
            "sicro_code": link.sicro_code,
            "sicro_description": link.sicro_description,
            "sicro_unit": link.sicro_unit,
            "anp_product_id": link.anp_product_id,
            "anp_product_name": names.get(link.anp_product_id) or link.anp_product_name,
            "suggested_product_id": None,
            "suggested_product_name": "",
        })
    rows.sort(key=lambda row: row["sicro_code"])
    if products and any(row["anp_product_id"] and row["anp_product_id"] not in names for row in rows):
        messages.append("Há vínculo com produto da ANP que não existe mais no pricebook-engine.")
    if rows and not any(row["anp_product_id"] for row in rows):
        messages.append("Nenhum material do SICRO vinculado a produto da ANP neste orçamento.")
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "materials": rows,
        "anp_products": [
            {"id": product.id, "name": product.name, "discontinued_after": _date(product.discontinued_after)}
            for product in products
        ],
        "messages": messages,
    }


@api_view(["GET", "PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetAnpScope])
def budget_anp_materials(request, budget_id: int):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "GET":
        return Response(_data(budget))

    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": "Orçamento finalizado não pode ser alterado."}, status=status.HTTP_409_CONFLICT)
    serializer = LinksSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    wanted: dict[str, int] = {}
    for item in serializer.validated_data["materials"]:
        code = item["sicro_code"].strip().upper()
        if code in wanted:
            return Response({"materials": [f"{code} aparece mais de uma vez."]}, status=status.HTTP_400_BAD_REQUEST)
        if item.get("anp_product_id"):
            wanted[code] = item["anp_product_id"]

    current = {link.sicro_code: link for link in application.budget_links(budget)}
    options, products = {}, {}
    if wanted:
        source = application.get_anp_source()
        try:
            options = {option.code: option for option in source.sicro_materials()}
            products = {product.id: product for product in source.products()}
        except PricebookError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        unknown = sorted(code for code in wanted if code not in options and code not in current)
        if unknown:
            return Response(
                {"materials": [f"Material asfáltico do SICRO não cadastrado no pricebook-engine: {', '.join(unknown)}."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        missing = sorted({product_id for product_id in wanted.values() if product_id not in products})
        if missing:
            return Response(
                {"materials": [f"Produto da ANP não cadastrado no pricebook-engine: {', '.join(map(str, missing))}."]},
                status=status.HTTP_400_BAD_REQUEST,
            )

    user_id = principal(request).user_id
    with transaction.atomic():
        BudgetAnpMaterial.objects.filter(budget=budget).exclude(sicro_code__in=list(wanted)).delete()
        for code, product_id in wanted.items():
            option = options.get(code)
            link = current.get(code) or BudgetAnpMaterial(budget=budget, sicro_code=code)
            if option is not None:
                link.sicro_description = option.description[:255]
                link.sicro_unit = option.unit[:10]
            link.anp_product_id = product_id
            link.anp_product_name = products[product_id].name[:200]
            link.updated_by_user_id = user_id
            link.save()
        application.sync_substitution_descriptions(budget)
    return Response(_data(budget))
