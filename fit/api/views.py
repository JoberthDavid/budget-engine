"""UC-9: FIT — fator de interferência do tráfego do orçamento.

GET budgets/<id>/fit   configuração gravada e o cálculo do FIT
PUT budgets/<id>/fit   grava e devolve o mesmo que o GET:
    {"method": "DNIT_2017_GRAFICO_01", "base_year": 2019,
     "target_year": 2024, "growth_rate": "0.03",
     "stretches": [{"snv": "010BG00090", "start": "ENTR GO-118(A)",
                    "end": "ENTR GO-430(A)", "length_km": "5.112",
                    "base_vmd": 3006}],
     "urban_centers": [{"city": "São João d'Aliança",
                        "perimeter_km": "2.8", "factor": "0.05"}]}
    Todos os campos são opcionais: o que não vier fica como está. As
    listas (trechos, centros urbanos) trocam a lista gravada inteira.
    Frações: 0.03 = 3%.

As composições sujeitas ao FIT são marcadas uma a uma numa configuração
1:1 com BudgetComposition, atualizada por PATCH budget-compositions/<id>;
aqui só aparecem, em "compositions", para conferência.

O cálculo está em fit/domain/calculation.py. O FIT entra no cálculo do
orçamento nas composições marcadas (fit/application.py).
Orçamento finalizado não muda (409).
"""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.abc_views import _decimals_as_strings
from app.api.budget_permissions import _MethodScope
from app.models import Budget
from fit import application
from fit.domain import calculation
from fit.models import BudgetFit, FitStretch, FitUrbanCenter
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."
KM_PLACES = Decimal("0.001")
RATE_PLACES = Decimal("0.0001")


class HasBudgetFitScope(_MethodScope):
    method_scopes = {"GET": "budgets:budgets:read", "PUT": "budgets:budgets:update"}


def _km():
    return serializers.DecimalField(10, 3, min_value=Decimal("0"))


class StretchSerializer(serializers.Serializer):
    snv = serializers.CharField(max_length=20)
    start = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    end = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    length_km = _km()
    base_vmd = serializers.IntegerField(min_value=0, max_value=1_000_000)


class UrbanCenterSerializer(serializers.Serializer):
    city = serializers.CharField(max_length=120)
    perimeter_km = _km()
    factor = serializers.DecimalField(
        6,
        4,
        min_value=Decimal("0"),
        max_value=calculation.URBAN_FACTOR_MAX,
        required=False,
        default=calculation.DEFAULT_URBAN_FACTOR,
    )


class FitSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=list(calculation.METHODS), required=False)
    base_year = serializers.IntegerField(min_value=1950, max_value=2100, required=False)
    target_year = serializers.IntegerField(min_value=1950, max_value=2100, required=False)
    growth_rate = serializers.DecimalField(
        6, 4, min_value=Decimal("0"), max_value=Decimal("1"), required=False
    )
    stretches = StretchSerializer(many=True, required=False)
    urban_centers = UrbanCenterSerializer(many=True, required=False)


def _issue(issue: calculation.FitIssue) -> dict:
    return {
        "code": issue.code,
        "severity": issue.severity,
        "entity_id": issue.entity_id,
        "message": issue.message,
    }


def _data(budget: Budget) -> dict:
    record, result = application.load(budget)
    fit_flags = application.composition_fit_flags(budget)
    settings = (
        application.default_settings(budget)
        if record is None
        else calculation.FitSettings(
            method=record.method,
            base_year=record.base_year,
            target_year=record.target_year,
            growth_rate=record.growth_rate,
        )
    )

    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "configured": record is not None,
        "method": settings.method,
        "methods": [{"code": code, "label": label} for code, label in calculation.METHODS.items()],
        "base_year": settings.base_year,
        "target_year": settings.target_year,
        "growth_rate": Decimal(settings.growth_rate).quantize(RATE_PLACES),
        "compositions": [
            {
                "id": composition.pk,
                "service_id": composition.service_id,
                "service_code": composition.service.code,
                "service_description": composition.service.description,
                "composition_id": composition.composition_id,
                "fit_applies": fit_flags.get(composition.pk, False),
            }
            for composition in budget.compositions.select_related("service").order_by(
                "service__label", "service_id", "label", "pk"
            )
        ],
        "curve": {
            "origin_vmd": calculation.CURVE_ORIGIN_VMD,
            "vmd_per_percent": calculation.CURVE_VMD_PER_PERCENT,
            "checked_min_vmd": calculation.CURVE_CHECKED_MIN,
            "checked_max_vmd": calculation.CURVE_CHECKED_MAX,
        },
        "stretches": [
            {
                "snv": item.stretch.snv,
                "start": item.stretch.start,
                "end": item.stretch.end,
                "length_km": Decimal(item.stretch.length_km).quantize(KM_PLACES),
                "base_vmd": item.stretch.base_vmd,
                "projected_vmd": item.projected_vmd,
                "proportion": item.proportion,
                "fit": item.fit,
                "weighted_fit": item.weighted_fit,
            }
            for item in result.stretches
        ],
        "urban_centers": [
            {
                "city": item.center.city,
                "perimeter_km": Decimal(item.center.perimeter_km).quantize(KM_PLACES),
                "factor": Decimal(item.center.factor).quantize(RATE_PLACES),
                "proportion": item.proportion,
                "interference": item.interference,
            }
            for item in result.urban_centers
        ],
        "result": {
            "total_km": Decimal(result.total_km).quantize(KM_PLACES),
            "weighted_vmd": result.weighted_vmd,
            "weighted_fit": result.weighted_fit,
            "urban_interference": result.urban_interference,
            "fit": result.fit,
        },
        "issues": [_issue(issue) for issue in result.issues],
    }


@api_view(["GET", "PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetFitScope])
def budget_fit(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)

    if request.method == "GET":
        return Response(_decimals_as_strings(_data(budget)))

    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)

    serializer = FitSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = dict(serializer.validated_data)
    stretches = data.pop("stretches", None)
    urban_centers = data.pop("urban_centers", None)

    with transaction.atomic():
        record = BudgetFit.objects.select_for_update().filter(budget=budget).first()
        if record is None:
            defaults = application.default_settings(budget)
            record = BudgetFit(
                budget=budget,
                base_year=defaults.base_year,
                target_year=defaults.target_year,
            )
        for name, value in data.items():
            setattr(record, name, value)

        if record.target_year < record.base_year:
            transaction.set_rollback(True)
            return Response(
                {"target_year": ["O ano alvo não pode ser anterior ao ano da contagem."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        record.save()

        if stretches is not None:
            record.stretches.all().delete()
            FitStretch.objects.bulk_create(
                FitStretch(fit=record, position=index, **item) for index, item in enumerate(stretches)
            )

        if urban_centers is not None:
            record.urban_centers.all().delete()
            FitUrbanCenter.objects.bulk_create(
                FitUrbanCenter(fit=record, position=index, **item)
                for index, item in enumerate(urban_centers)
            )

    return Response(_decimals_as_strings(_data(budget)))
