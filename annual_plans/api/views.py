"""UC-12: PATO — Plano Anual de Trabalho e Orçamento.

GET    budgets/<id>/annual-plan          estrutura do orçamento (grupos,
                                         serviços, composições), NER e os
                                         planos com as medições e as
                                         quantidades calculadas
GET    budgets/<id>/annual-plan/report   custo e preço de cada plano (pelo
                                         cálculo do orçamento)
POST   budgets/<id>/annual-plans         {"year": 2026, "mode": "INDEPENDENT"
                                          | "REPEAT", "source_plan_id": 3,
                                          "start_date", "end_date"}
PATCH  annual-plans/<id>                 os mesmos campos; repetição →
                                         independente copia as medições
DELETE annual-plans/<id>
PUT    annual-plans/<id>/services        {"services": [{"service_id": 7,
                                          "quantity_mode": "INVENTORY_X_EFFORT",
                                          "inventory_quantity": "294.4",
                                          "inventory_unit": "km",
                                          "effort_source": "MANUAL" | "NER",
                                          "effort_level": "0.01",
                                          "effort_unit": "m/m",
                                          "direct_quantity": "0",
                                          "justification": ""}
                                         | {"service_id": 8, "remove": true}]}
                                         grava só os serviços enviados
POST   annual-plans/<id>/apply           grava as quantidades do plano nos
                                         serviços do orçamento

A estrutura não tem cadastro próprio: é a do orçamento (serviços, grupos
em budgets/<id>/service-groups e composições). Orçamento finalizado não
muda (409).
"""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from annual_plans import application, domain
from annual_plans.models import AnnualWorkPlan, ServicePlan
from app.api.abc_views import _decimals_as_strings
from app.api.budget_permissions import _MethodScope
from app.models import Budget
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."


class HasAnnualPlanScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "POST": "budgets:budgets:update",
        "PUT": "budgets:budgets:update",
        "PATCH": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }


def get_calculate_budget():
    """Cálculo do orçamento (trocado nos testes)."""
    from app.api.views import get_calculate_budget as default

    return default()


def _finalized():
    return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)


def _error(field: str, message: str):
    return Response({field: [message]}, status=status.HTTP_400_BAD_REQUEST)


class PlanSerializer(serializers.Serializer):
    year = serializers.IntegerField(min_value=1950, max_value=2100, required=False)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    mode = serializers.ChoiceField(choices=AnnualWorkPlan.Mode.choices, required=False)
    source_plan_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


def _quantity(places: int = 4):
    return serializers.DecimalField(20, places, min_value=0, required=False)


class ServicePlanSerializer(serializers.Serializer):
    service_id = serializers.IntegerField(min_value=1)
    remove = serializers.BooleanField(required=False, default=False)
    quantity_mode = serializers.ChoiceField(choices=ServicePlan.QuantityMode.choices, required=False)
    inventory_quantity = _quantity()
    inventory_unit = serializers.CharField(max_length=20, allow_blank=True, required=False)
    effort_source = serializers.ChoiceField(choices=ServicePlan.EffortSource.choices, required=False)
    effort_level = _quantity(6)
    effort_unit = serializers.CharField(max_length=30, allow_blank=True, required=False)
    direct_quantity = _quantity()
    justification = serializers.CharField(allow_blank=True, required=False)


class ServicePlansSerializer(serializers.Serializer):
    services = ServicePlanSerializer(many=True)


def _plan_data(plan: AnnualWorkPlan, services, ner, issues) -> dict:
    works = application.work_quantities(plan, ner)
    rows = []
    for service in services:
        if service.pk not in works:
            continue
        item, work = works[service.pk]
        if work.missing_ner:
            issues.append(
                {
                    "code": "PLAN_NER_MISSING",
                    "severity": "WARNING",
                    "entity_id": str(service.pk),
                    "message": (
                        f"PATO {plan.year}: o serviço {service.code} usa o NER do orçamento, "
                        "mas o orçamento não tem NER vinculado (esforço 0)."
                    ),
                }
            )
        rows.append(
            {
                "service_id": service.pk,
                "inherited": item.plan_id != plan.pk,
                "quantity_mode": item.quantity_mode,
                "inventory_quantity": item.inventory_quantity,
                "inventory_unit": item.inventory_unit,
                "effort_source": item.effort_source,
                "effort_level": work.effort_level if item.effort_source == "NER" else item.effort_level,
                "effort_unit": item.effort_unit,
                "direct_quantity": item.direct_quantity,
                "justification": item.justification,
                "work_quantity": work.quantity,
                "service_quantity": service.quantity,
                "compositions": [
                    {
                        "id": composition.pk,
                        "quantity": domain.composition_quantity(work.quantity, composition.factor),
                    }
                    for composition in service.compositions.all()
                ],
            }
        )
    return {
        "id": plan.pk,
        "year": plan.year,
        "start_date": plan.start_date.isoformat(),
        "end_date": plan.end_date.isoformat(),
        "mode": plan.mode,
        "source_plan_id": plan.source_plan_id,
        "source_year": plan.source_plan.year if plan.source_plan_id else None,
        "applied_at": plan.applied_at.isoformat() if plan.applied_at else None,
        "services": rows,
    }


def _data(budget: Budget) -> dict:
    ner = application.budget_ner(budget)
    services = list(application.ordered_services(budget))
    plans = list(
        budget.annual_plans.select_related("source_plan").prefetch_related("service_plans")
    )
    issues: list[dict] = []
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "ner": ner,
        "groups": [
            {"id": group.pk, "code": group.code, "description": group.description, "position": group.position}
            for group in budget.service_groups.all()
        ],
        "services": [
            {
                "id": service.pk,
                "group_id": service.group_id,
                "code": service.code,
                "description": service.description,
                "unit": service.unit,
                "quantity": service.quantity,
                "compositions": [
                    {
                        "id": composition.pk,
                        "composition_id": composition.composition_id,
                        "reference_base_date": composition.reference_base_date.isoformat(),
                        "factor": composition.factor,
                    }
                    for composition in service.compositions.all()
                ],
            }
            for service in services
        ],
        "plans": [_plan_data(plan, services, ner, issues) for plan in plans],
        "issues": issues,
    }


def _respond(budget: Budget, code=status.HTTP_200_OK, **extra):
    budget = Budget.objects.select_related("mowing_workload__calculation").get(pk=budget.pk)
    return Response(_decimals_as_strings({**_data(budget), **extra}), status=code)


def _load_budget(budget_id) -> Budget:
    return get_object_or_404(Budget.objects.select_related("mowing_workload__calculation"), pk=budget_id)


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasAnnualPlanScope])
def budget_annual_plan(request, budget_id):
    return _respond(_load_budget(budget_id))


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasAnnualPlanScope])
def budget_annual_plan_report(request, budget_id):
    budget = _load_budget(budget_id)
    return Response(_decimals_as_strings(application.report(budget, get_calculate_budget())))


def _validate_source(plan: AnnualWorkPlan | None, budget: Budget, mode: str, source_id):
    """(plano de origem, erro)."""
    if mode != AnnualWorkPlan.Mode.REPEAT:
        return None, None
    if not source_id:
        return None, _error("source_plan_id", "Informe o plano repetido.")
    source = budget.annual_plans.filter(pk=source_id).first()
    if source is None:
        return None, _error("source_plan_id", "O plano repetido não é deste orçamento.")
    if plan is not None and application.would_loop(plan, source):
        return None, _error("source_plan_id", "Um plano não pode repetir a si mesmo.")
    return source, None


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasAnnualPlanScope])
def budget_annual_plans(request, budget_id):
    budget = _load_budget(budget_id)
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    serializer = PlanSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    year = data.get("year")
    if year is None:
        return _error("year", "Informe o ano do plano.")
    if budget.annual_plans.filter(year=year).exists():
        return _error("year", f"Já há um plano de {year} neste orçamento.")
    mode = data.get("mode", AnnualWorkPlan.Mode.INDEPENDENT)
    source, error = _validate_source(None, budget, mode, data.get("source_plan_id"))
    if error:
        return error
    start = data.get("start_date", date(year, 1, 1))
    end = data.get("end_date", date(year, 12, 31))
    if end < start:
        return _error("end_date", "O fim não pode ser antes do início.")
    AnnualWorkPlan.objects.create(
        budget=budget, year=year, start_date=start, end_date=end, mode=mode, source_plan=source
    )
    return _respond(budget, status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasAnnualPlanScope])
def annual_plan_detail(request, plan_id):
    plan = get_object_or_404(AnnualWorkPlan.objects.select_related("budget"), pk=plan_id)
    budget = plan.budget
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()

    if request.method == "DELETE":
        with transaction.atomic():
            # Quem repetia este plano passa a ter as medições dele.
            for follower in plan.repeated_by.all():
                application.materialize(follower)
                follower.mode = AnnualWorkPlan.Mode.INDEPENDENT
                follower.source_plan = None
                follower.save(update_fields=["mode", "source_plan", "updated_at"])
            plan.delete()
        return _respond(budget)

    serializer = PlanSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    year = data.get("year", plan.year)
    if budget.annual_plans.filter(year=year).exclude(pk=plan.pk).exists():
        return _error("year", f"Já há um plano de {year} neste orçamento.")
    mode = data.get("mode", plan.mode)
    source_id = data.get("source_plan_id", plan.source_plan_id) if "source_plan_id" in data or mode == plan.mode else data.get("source_plan_id")
    source, error = _validate_source(plan, budget, mode, source_id)
    if error:
        return error
    start = data.get("start_date", plan.start_date if year == plan.year else date(year, 1, 1))
    end = data.get("end_date", plan.end_date if year == plan.year else date(year, 12, 31))
    if end < start:
        return _error("end_date", "O fim não pode ser antes do início.")

    with transaction.atomic():
        if plan.mode == AnnualWorkPlan.Mode.REPEAT and mode == AnnualWorkPlan.Mode.INDEPENDENT:
            application.materialize(plan)
        if mode == AnnualWorkPlan.Mode.REPEAT:
            plan.service_plans.all().delete()
        plan.year, plan.start_date, plan.end_date = year, start, end
        plan.mode, plan.source_plan = mode, source
        plan.save()
    return _respond(budget)


@api_view(["PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasAnnualPlanScope])
def annual_plan_services(request, plan_id):
    plan = get_object_or_404(AnnualWorkPlan.objects.select_related("budget"), pk=plan_id)
    budget = plan.budget
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if plan.mode == AnnualWorkPlan.Mode.REPEAT:
        return Response(
            {"detail": "Plano em repetição usa as medições do plano repetido; torne-o independente para editar."},
            status=status.HTTP_409_CONFLICT,
        )
    serializer = ServicePlansSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    items = serializer.validated_data["services"]
    ids = {item["service_id"] for item in items}
    known = set(budget.services.filter(pk__in=ids).values_list("pk", flat=True))
    missing = sorted(ids - known)
    if missing:
        return _error("services", f"Serviço(s) fora do orçamento: {', '.join(map(str, missing))}.")

    with transaction.atomic():
        for item in items:
            item = dict(item)
            service_id = item.pop("service_id")
            if item.pop("remove", False):
                plan.service_plans.filter(service_id=service_id).delete()
                continue
            record = plan.service_plans.filter(service_id=service_id).first() or ServicePlan(
                plan=plan, service_id=service_id
            )
            for name, value in item.items():
                setattr(record, name, value)
            record.save()
    return _respond(budget)


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasAnnualPlanScope])
def annual_plan_apply(request, plan_id):
    plan = get_object_or_404(AnnualWorkPlan.objects.select_related("budget", "source_plan"), pk=plan_id)
    budget = plan.budget
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    result = application.apply_to_budget(plan)
    return _respond(budget, applied={"plan_id": plan.pk, "updated": result.updated, "skipped": result.skipped})
