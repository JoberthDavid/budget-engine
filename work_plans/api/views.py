"""UC-12: planos de trabalho do orçamento.

GET    budgets/<id>/work-plans          estrutura do orçamento (grupos,
                                        serviços, composições), fonte das
                                        quantidades, NER e a lista de planos
POST   budgets/<id>/work-plans          {"name", "start_date", "end_date",
                                         "mode": "INDEPENDENT" | "REPEAT",
                                         "source_plan_id"}
GET    work-plans/<id>                  o plano com a medição e a quantidade
                                        de cada serviço do orçamento
PATCH  work-plans/<id>                  os mesmos campos do POST
DELETE work-plans/<id>
PUT    work-plans/<id>/services         {"services": [{"service_id", ...medição}
                                         | {"service_id", "remove": true}]}
GET    work-plans/<id>/calculation      o cálculo do orçamento com as
                                        quantidades do plano (mesma resposta
                                        do calcular-orcamento)
GET/PUT/DELETE work-plans/<id>/schedule cronograma do plano (como o UC-06)

A estrutura é a do orçamento: grupos em budgets/<id>/service-groups,
serviços e composições nas rotas do orçamento. Cada mudança nos planos
atualiza as quantidades do orçamento quando ele soma os planos
(quantity_source=WORK_PLANS). Orçamento finalizado não muda (409).
"""

from __future__ import annotations

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.abc_views import _decimals_as_strings
from app.api.budget_permissions import _MethodScope
from app.api.schedule_views import ScheduleInputSerializer
from app.api.views import calculation_response_data
from app.application.schedule import ScheduleError
from app.models import Budget
from security.authentication import ManifoldJWTAuthentication
from work_plans import application, domain
from work_plans.models import WorkPlan, WorkPlanSchedule, WorkPlanService
from work_plans.schedule import plan_schedule_data, save_plan_schedule

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."


class HasWorkPlanScope(_MethodScope):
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
    name = serializers.CharField(max_length=120, required=False)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    mode = serializers.ChoiceField(choices=WorkPlan.Mode.choices, required=False)
    source_plan_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


def _decimal(places: int):
    return serializers.DecimalField(20, places, min_value=0, required=False)


class MeasurementSerializer(serializers.Serializer):
    service_id = serializers.IntegerField(min_value=1)
    remove = serializers.BooleanField(required=False, default=False)
    quantity_mode = serializers.ChoiceField(choices=WorkPlanService.QuantityMode.choices, required=False)
    inventory_quantity = _decimal(4)
    inventory_unit = serializers.CharField(max_length=20, allow_blank=True, required=False)
    effort_source = serializers.ChoiceField(choices=WorkPlanService.EffortSource.choices, required=False)
    effort_level = _decimal(6)
    effort_unit = serializers.CharField(max_length=30, allow_blank=True, required=False)
    direct_quantity = _decimal(4)
    justification = serializers.CharField(allow_blank=True, required=False)
    # {"<id da composição do serviço>": "justificativa"}; texto vazio retira.
    composition_justifications = serializers.DictField(
        child=serializers.CharField(allow_blank=True, trim_whitespace=True), required=False
    )


class MeasurementsSerializer(serializers.Serializer):
    services = MeasurementSerializer(many=True)


def _load_budget(budget_id) -> Budget:
    return get_object_or_404(Budget.objects.select_related("mowing_workload__calculation"), pk=budget_id)


def _load_plan(plan_id) -> WorkPlan:
    return get_object_or_404(
        WorkPlan.objects.select_related("budget__mowing_workload__calculation", "source_plan"), pk=plan_id
    )


def _structure(budget: Budget) -> dict:
    services = budget.services.select_related("group").prefetch_related("compositions__fit_configuration").order_by("label", "id")
    return {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "quantity_source": budget.quantity_source,
        "ner": application.budget_ner(budget),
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
                        "unit": composition.unit,
                        "fit_applies": (
                            composition.fit_configuration.applies
                            if hasattr(composition, "fit_configuration")
                            else False
                        ),
                    }
                    for composition in service.compositions.all()
                ],
            }
            for service in services
        ],
    }


def _plan_summary(plan: WorkPlan, ner) -> dict:
    quantities = application.plan_quantities(plan, ner)
    return {
        "id": plan.pk,
        "name": plan.name,
        "start_date": plan.start_date.isoformat(),
        "end_date": plan.end_date.isoformat(),
        "mode": plan.mode,
        "source_plan_id": plan.source_plan_id,
        "source_plan_name": plan.source_plan.name if plan.source_plan_id else None,
        "measured_services": len([q for q in quantities.values() if q > 0]),
        "has_schedule": WorkPlanSchedule.objects.filter(plan=plan).exists(),
    }


def _budget_data(budget: Budget, **extra) -> dict:
    ner = application.budget_ner(budget)
    plans = budget.work_plans.select_related("source_plan").prefetch_related("services")
    return {**_structure(budget), "plans": [_plan_summary(plan, ner) for plan in plans], **extra}


def _plan_data(plan: WorkPlan, **extra) -> dict:
    budget = Budget.objects.select_related("mowing_workload__calculation").get(pk=plan.budget_id)
    plan = WorkPlan.objects.select_related("source_plan").prefetch_related("services").get(pk=plan.pk)
    structure = _structure(budget)
    ner = structure["ner"]
    works = application.work_quantities(plan, ner)
    issues = []
    measurements = []
    for service in structure["services"]:
        if service["id"] not in works:
            continue
        item, work = works[service["id"]]
        if work.missing_ner:
            issues.append(
                {
                    "code": "PLAN_NER_MISSING",
                    "severity": "WARNING",
                    "entity_id": str(service["id"]),
                    "message": (
                        f"O serviço {service['code']} usa o NER do orçamento, mas o orçamento "
                        "não tem NER vinculado (esforço 0)."
                    ),
                }
            )
        measurements.append(
            {
                "service_id": service["id"],
                "inherited": item.plan_id != plan.pk,
                "quantity_mode": item.quantity_mode,
                "inventory_quantity": item.inventory_quantity,
                "inventory_unit": item.inventory_unit,
                "effort_source": item.effort_source,
                "effort_level": work.effort_level if item.effort_source == "NER" else item.effort_level,
                "effort_unit": item.effort_unit,
                "direct_quantity": item.direct_quantity,
                "justification": item.justification,
                "composition_justifications": item.composition_justifications or {},
                "quantity": work.quantity,
                "compositions": [
                    {"id": composition["id"], "quantity": domain.composition_quantity(work.quantity, composition["factor"])}
                    for composition in service["compositions"]
                ],
            }
        )
    return {
        **structure,
        "plan": {**_plan_summary(plan, ner), "measurements": measurements},
        "issues": issues,
        **extra,
    }


def _respond(data: dict, code=status.HTTP_200_OK):
    return Response(_decimals_as_strings(data), status=code)


def _validate_source(plan: WorkPlan | None, budget: Budget, mode: str, source_id):
    if mode != WorkPlan.Mode.REPEAT:
        return None, None
    if not source_id:
        return None, _error("source_plan_id", "Informe o plano repetido.")
    source = budget.work_plans.filter(pk=source_id).first()
    if source is None:
        return None, _error("source_plan_id", "O plano repetido não é deste orçamento.")
    if plan is not None and application.would_loop(plan, source):
        return None, _error("source_plan_id", "Um plano não pode repetir a si mesmo.")
    return source, None


def _sync(budget: Budget) -> list[int]:
    return application.sync_budget_quantities(budget)


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasWorkPlanScope])
def budget_work_plans(request, budget_id):
    budget = _load_budget(budget_id)
    if request.method == "GET":
        return _respond(_budget_data(budget))
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    serializer = PlanSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    name = (data.get("name") or "").strip()
    if not name:
        return _error("name", "Informe o nome do plano.")
    if budget.work_plans.filter(name=name).exists():
        return _error("name", f"Já há um plano {name} neste orçamento.")
    start, end = data.get("start_date"), data.get("end_date")
    if start is None or end is None:
        return _error("start_date", "Informe o início e o fim do plano.")
    if end < start:
        return _error("end_date", "O fim não pode ser antes do início.")
    mode = data.get("mode", WorkPlan.Mode.INDEPENDENT)
    source, error = _validate_source(None, budget, mode, data.get("source_plan_id"))
    if error:
        return error
    plan = WorkPlan.objects.create(
        budget=budget, name=name, start_date=start, end_date=end, mode=mode, source_plan=source
    )
    changed = _sync(budget)
    return _respond(_plan_data(plan, budget_quantities_changed=changed), status.HTTP_201_CREATED)


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasWorkPlanScope])
def work_plan_detail(request, plan_id):
    plan = _load_plan(plan_id)
    budget = plan.budget
    if request.method == "GET":
        return _respond(_plan_data(plan))
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()

    if request.method == "DELETE":
        with transaction.atomic():
            # Quem repetia este plano passa a ter as medições dele.
            for follower in plan.repeated_by.all():
                application.materialize(follower)
                follower.mode = WorkPlan.Mode.INDEPENDENT
                follower.source_plan = None
                follower.save(update_fields=["mode", "source_plan", "updated_at"])
            plan.delete()
            changed = _sync(budget)
        return _respond(_budget_data(budget, budget_quantities_changed=changed))

    serializer = PlanSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    name = (data.get("name") or plan.name).strip()
    if budget.work_plans.filter(name=name).exclude(pk=plan.pk).exists():
        return _error("name", f"Já há um plano {name} neste orçamento.")
    start = data.get("start_date", plan.start_date)
    end = data.get("end_date", plan.end_date)
    if end < start:
        return _error("end_date", "O fim não pode ser antes do início.")
    mode = data.get("mode", plan.mode)
    source_id = data["source_plan_id"] if "source_plan_id" in data else plan.source_plan_id
    source, error = _validate_source(plan, budget, mode, source_id)
    if error:
        return error

    with transaction.atomic():
        if plan.mode == WorkPlan.Mode.REPEAT and mode == WorkPlan.Mode.INDEPENDENT:
            application.materialize(plan)
        if mode == WorkPlan.Mode.REPEAT:
            plan.services.all().delete()
        plan.name, plan.start_date, plan.end_date = name, start, end
        plan.mode, plan.source_plan = mode, source
        plan.save()
        changed = _sync(budget)
    return _respond(_plan_data(plan, budget_quantities_changed=changed))


@api_view(["PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasWorkPlanScope])
def work_plan_services(request, plan_id):
    plan = _load_plan(plan_id)
    budget = plan.budget
    if budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if plan.mode == WorkPlan.Mode.REPEAT:
        return Response(
            {"detail": "Plano que repete outro usa as medições dele; passe-o para medições próprias para editar."},
            status=status.HTTP_409_CONFLICT,
        )
    serializer = MeasurementsSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    items = serializer.validated_data["services"]
    ids = {item["service_id"] for item in items}
    known = set(budget.services.filter(pk__in=ids).values_list("pk", flat=True))
    missing = sorted(ids - known)
    if missing:
        return _error("services", f"Serviço(s) fora do orçamento: {', '.join(map(str, missing))}.")
    ner = application.budget_ner(budget)
    compositions_by_service: dict[int, list[int]] = {}
    for composition_pk, owner in budget.compositions.filter(service_id__in=ids).values_list("pk", "service_id"):
        compositions_by_service.setdefault(owner, []).append(composition_pk)
    with transaction.atomic():
        for item in items:
            item = dict(item)
            service_id = item.pop("service_id")
            if item.pop("remove", False):
                plan.services.filter(service_id=service_id).delete()
                continue
            record = plan.services.filter(service_id=service_id).first() or WorkPlanService(
                plan=plan, service_id=service_id
            )
            justifications = item.pop("composition_justifications", None)
            if justifications is not None:
                own = {str(pk) for pk in compositions_by_service.get(service_id, ())}
                bad = sorted(set(justifications) - own)
                if bad:
                    transaction.set_rollback(True)
                    return _error(
                        "composition_justifications",
                        f"Composição(ões) fora do serviço {service_id}: {', '.join(bad)}.",
                    )
                record.composition_justifications = {
                    key: text for key, text in justifications.items() if text
                }
            for name, value in item.items():
                setattr(record, name, value)
            record.quantity = domain.work_quantity(application.to_measurement(record), ner).quantity
            record.save()
        changed = _sync(budget)
    return _respond(_plan_data(plan, budget_quantities_changed=changed))


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasWorkPlanScope])
def work_plan_calculation(request, plan_id):
    plan = _load_plan(plan_id)
    # 13, passo 3: plano de orçamento finalizado devolve o resultado guardado.
    if plan.budget.status == Budget.Status.FINALIZED:
        from input_values.finalization import stored, summary

        finalized = stored(plan.budget)
        if finalized is not None and str(plan.pk) in finalized.plans:
            return Response({**finalized.plans[str(plan.pk)], "finalization": summary(finalized)})
    calculation_id, calculated, issues = get_calculate_budget().execute(application.plan_calculation_request(plan))
    return Response(calculation_response_data(calculation_id, calculated, issues))


@api_view(["GET", "PUT", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasWorkPlanScope])
def work_plan_schedule(request, plan_id):
    plan = _load_plan(plan_id)
    if request.method == "GET":
        return _respond(plan_schedule_data(plan))
    if plan.budget.status == Budget.Status.FINALIZED:
        return _finalized()
    if request.method == "DELETE":
        WorkPlanSchedule.objects.filter(plan=plan).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    serializer = ScheduleInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        save_plan_schedule(plan, serializer.validated_data)
    except ScheduleError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return _respond(plan_schedule_data(plan))
