"""Administração local do orçamento (Manual de Custos, Vol. 07, Tabela A2).

GET  budgets/<id>/local-administration              dados, linhas e o que falta
PUT  budgets/<id>/local-administration              grava o que o usuário informa
POST budgets/<id>/local-administration/workforce    estima a mão de obra pelas horas
POST budgets/<id>/local-administration/composition  cria ou atualiza a composição

No PUT, o campo que não vier fica como está; as listas (adjustments,
extras, controls) são substituídas inteiras. Orçamento finalizado: 409.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.api.canteiro_views import FINALIZED_DETAIL
from app.models import Budget
from local_administration import application
from local_administration.domain import calculation as calc
from local_administration.domain import reference as ref
from local_administration.models import (
    LocalAdministration,
    LocalAdministrationAdjustment,
    LocalAdministrationComposition,
    LocalAdministrationControl,
    LocalAdministrationExtra,
)
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication

logger = logging.getLogger(__name__)


class HasLocalAdministrationScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "PUT": "budgets:budgets:update",
        "POST": "budgets:budgets:update",
    }


def _km(**options):
    return serializers.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal(0), required=False, **options
    )


def _monthly(**options):
    return serializers.DecimalField(max_digits=14, decimal_places=6, min_value=Decimal(0), **options)


def _justification(**options):
    return serializers.CharField(max_length=500, required=False, allow_blank=True, default="", **options)


def _repeated(rows, name):
    seen = set()
    for row in rows:
        if row[name] in seen:
            raise serializers.ValidationError(f"{row[name]} repetido.")
        seen.add(row[name])
    return rows


class AdjustmentSerializer(serializers.Serializer):
    key = serializers.ChoiceField(choices=[line.key for line in ref.LINES])
    quantity = _monthly(required=False, allow_null=True, default=None)
    substitute_code = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    justification = _justification()

    def validate(self, attrs):
        line = ref.BY_KEY[attrs["key"]]
        code = attrs["substitute_code"]
        if code and code not in {option.code for option in ref.EQUIVALENTS.get(line.code, ())}:
            raise serializers.ValidationError(f"{code} não é equivalente previsto para {line.code}.")
        if attrs["quantity"] is not None and not attrs["justification"].strip():
            raise serializers.ValidationError(f"Justifique a quantidade alterada de {line.description}.")
        return attrs


class ExtraSerializer(serializers.Serializer):
    code = serializers.ChoiceField(choices=list(ref.EXTRAS))
    quantity = _monthly()
    justification = _justification()

    def validate(self, attrs):
        if not attrs["justification"].strip():
            raise serializers.ValidationError(f"Justifique a inclusão de {ref.EXTRAS[attrs['code']][1]}.")
        return attrs


class ControlSerializer(serializers.Serializer):
    service_id = serializers.IntegerField(min_value=1)
    family = serializers.ChoiceField(choices=[family.key for family in ref.FAMILIES])
    conversion_factor = serializers.DecimalField(
        max_digits=16, decimal_places=6, min_value=Decimal("0.000001"), required=False, default=Decimal(1)
    )
    hourly_production = serializers.DecimalField(
        max_digits=16, decimal_places=6, min_value=Decimal("0.000001"), required=False, allow_null=True, default=None
    )


class LocalAdministrationSerializer(serializers.Serializer):
    dual_carriageway_km = _km()
    third_lane_km = _km()
    manual_lane_km = _km(allow_null=True)
    workers_source = serializers.ChoiceField(
        choices=LocalAdministration.WorkersSource.choices, required=False
    )
    manual_workers = serializers.DecimalField(
        max_digits=9, decimal_places=2, min_value=Decimal(0), required=False, allow_null=True
    )
    workers_basis = serializers.ChoiceField(choices=LocalAdministration.WorkersBasis.choices, required=False)
    adjustments = AdjustmentSerializer(many=True, required=False)
    extras = ExtraSerializer(many=True, required=False)
    controls = ControlSerializer(many=True, required=False)

    def validate_manual_lane_km(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError("Informe um total maior que zero ou deixe vazio.")
        return value

    def validate_adjustments(self, rows):
        return _repeated(rows, "key")

    def validate_extras(self, rows):
        return _repeated(rows, "code")

    def validate_controls(self, rows):
        seen = set()
        services = set(self.context["budget"].services.values_list("pk", flat=True))
        for row in rows:
            if row["service_id"] not in services:
                raise serializers.ValidationError(f"O serviço {row['service_id']} não é deste orçamento.")
            pair = (row["service_id"], row["family"])
            if pair in seen:
                raise serializers.ValidationError("Serviço associado duas vezes à mesma família.")
            seen.add(pair)
        return rows


def _availability(budget: Budget, result: calc.Result) -> tuple[set[str] | None, str]:
    codes = {line.reference_code for line in result.lines} | set(ref.EXTRAS)
    codes |= {option.code for options in ref.EQUIVALENTS.values() for option in options}
    try:
        return application.available_codes(budget, sorted(codes)), ""
    except PricebookError as exc:
        return None, str(exc)


def _line(line: calc.Line, available: set[str] | None) -> dict:
    def priced(code):
        return None if available is None else code in available

    return {
        "key": line.key,
        "parcel": line.parcel,
        "parcel_label": ref.PARCELS[line.parcel],
        "kind": line.kind,
        "group": line.group,
        "reference_code": line.reference_code,
        "code": line.code,
        "description": line.description,
        "source": line.source,
        "reference_quantity": line.reference_quantity,
        "quantity": line.quantity,
        "adjusted": line.adjusted,
        "justification": line.justification,
        "driver_included": line.driver_included,
        "unit": line.unit,
        "total": line.total,
        "input_use": line.use,
        # Tem preço no SICRO do orçamento? Nulo = não foi possível conferir.
        "priced": priced(line.code),
        "reference_priced": priced(line.reference_code),
        "equivalents": [
            {
                "code": option.code,
                "description": option.description,
                "with_driver": option.with_driver,
                "priced": priced(option.code),
            }
            for option in ref.EQUIVALENTS.get(line.reference_code, ())
            if not line.key.startswith("extra.")
        ],
    }


def payload(administration: LocalAdministration) -> dict:
    budget = administration.budget
    site = application.physical(budget)
    result = application.calculate(administration, site)
    available, price_error = _availability(budget, result)
    record = (
        LocalAdministrationComposition.objects.filter(budget=budget).select_related("main", "service").first()
    )
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "quantity_source": budget.quantity_source,
        "source_file_uf": budget.source_file_uf,
        "monetary_base_date": budget.monetary_base_date.isoformat(),
        "duration_months": site.duration_months,
        "segment_length_km": site.segment_length_km,
        "segment_length_source": site.segment_length_source,
        "dual_carriageway_km": administration.dual_carriageway_km,
        "third_lane_km": administration.third_lane_km,
        "manual_lane_km": administration.manual_lane_km,
        "lane_km": application.lane_km(administration, site),
        "linked_coefficient": result.linked_coefficient,
        "workers_source": administration.workers_source,
        "manual_workers": administration.manual_workers,
        "workers_basis": administration.workers_basis,
        "estimated_workers": administration.estimated_workers,
        "estimated_at": administration.estimated_at.isoformat() if administration.estimated_at else None,
        "peak_workers": result.peak_workers,
        "laboratory_teams": result.laboratory_teams,
        "forestry_teams": result.forestry_teams,
        "miscellaneous": ref.MISCELLANEOUS,
        "price_error": price_error,
        "lines": [_line(line, available) for line in result.lines],
        "controls": [
            {
                "service_id": row.service_id,
                "service_code": row.service.code,
                "family": row.family,
                "conversion_factor": row.conversion_factor,
                "hourly_production": row.hourly_production,
                "teams": calc.control_teams(
                    calc.Control(row.family, row.service.quantity, row.conversion_factor, row.hourly_production)
                ),
            }
            for row in administration.controls.select_related("service")
        ],
        "services": [
            {
                "id": service.pk,
                "code": service.code,
                "description": service.description,
                "unit": service.unit,
                "quantity": service.quantity,
            }
            for service in budget.services.order_by("label")
            if record is None or service.pk != record.service_id
        ],
        "families": [
            {"key": family.key, "group": family.group, "name": family.name, "unit": family.unit,
             "source": family.source, "needs_production": family.key == ref.FORESTRY_FAMILY}
            for family in ref.FAMILIES
        ],
        "extra_options": [
            {"code": code, "description": description, "kind": kind,
             "priced": None if available is None else code in available}
            for code, (kind, description) in ref.EXTRAS.items()
        ],
        "composition": {
            "id": record.main_id if record else None,
            "code": record.main.code if record else None,
            "description": record.main.description if record else None,
            "service_code": record.service.code if record and record.service else None,
            "missing": result.missing,
            "can_create": application.can_create(administration, site),
            "outdated": application.outdated(record, result),
        },
    }


def _administration(budget: Budget) -> LocalAdministration:
    administration, _ = LocalAdministration.objects.get_or_create(budget=budget)
    administration.budget = budget
    return administration


def _finalized(budget: Budget):
    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)
    return None


def _save(administration: LocalAdministration, data: dict) -> None:
    with transaction.atomic():
        for name in (
            "dual_carriageway_km", "third_lane_km", "manual_lane_km", "workers_source", "manual_workers",
            "workers_basis",
        ):
            if name in data:
                setattr(administration, name, data[name])
        administration.save()
        for name, model in (
            ("adjustments", LocalAdministrationAdjustment),
            ("extras", LocalAdministrationExtra),
            ("controls", LocalAdministrationControl),
        ):
            if name not in data:
                continue
            rows = data[name]
            if name == "adjustments":
                rows = [row for row in rows if row["quantity"] is not None or row["substitute_code"]]
            getattr(administration, name).all().delete()
            model.objects.bulk_create([model(administration=administration, **row) for row in rows])


@api_view(["GET", "PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasLocalAdministrationScope])
def budget_local_administration(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if request.method == "PUT":
        if (refused := _finalized(budget)) is not None:
            return refused
        serializer = LocalAdministrationSerializer(data=request.data, context={"budget": budget})
        serializer.is_valid(raise_exception=True)
        administration = _administration(budget)
        _save(administration, serializer.validated_data)
        return Response(payload(administration))
    return Response(payload(_administration(budget)))


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasLocalAdministrationScope])
def budget_local_administration_workforce(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if (refused := _finalized(budget)) is not None:
        return refused
    administration = _administration(budget)
    try:
        application.estimate_workers(administration)
    except application.LocalAdministrationError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(payload(administration))


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasLocalAdministrationScope])
def budget_local_administration_composition(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    if (refused := _finalized(budget)) is not None:
        return refused
    administration = _administration(budget)
    try:
        fixed = administration.adjustments.filter(key="safety.P9876", quantity__isnull=False).exists()
        if administration.workers_source == LocalAdministration.WorkersSource.ESTIMATE and not fixed:
            # As quantidades do orçamento podem ter mudado desde a última estimativa.
            application.estimate_workers(administration)
        result = application.create(budget, user_id=principal(request).user_id)
    except application.LocalAdministrationError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    data = payload(administration)
    data["composition"].update({"created": result.created, "messages": result.messages})
    return Response(data, status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK)
