"""UC-06: cronograma físico-financeiro do orçamento.

GET    budgets/<id>/schedule  o cronograma com valores mensais e acumulados,
                              ou {"schedule": null} se ainda não existe
PUT    budgets/<id>/schedule  cria ou substitui o prazo, o início e a
                              distribuição mensal dos serviços
DELETE budgets/<id>/schedule  apaga o cronograma

PUT:
    {
      "duration_months": 24,
      "start_month": "2027-01-01",     (o dia é ignorado: vale o mês)
      "distributions": [               (opcional)
        {"service_id": 7, "percentages": ["50", "50", ...]}
      ]
    }

Cada lista de percentuais tem um valor por mês e soma 100 %. O serviço que
não vem em "distributions" mantém a distribuição gravada, se ela tiver o
mesmo número de meses; senão, recebe a distribuição uniforme.

O valor de cada serviço é o preço com BDI do cálculo do orçamento. Serviço
sem distribuição gravada (incluído depois do cronograma) aparece com a
distribuição uniforme e "default_distribution": true. Com issue CRITICAL
no cálculo, o cronograma vem sem valores ("values" e "totals" nulos) e com
as issues.

Orçamento finalizado não muda (409), como o resto do orçamento.
"""

from datetime import date

from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.response import Response

from app.api.abc_views import _decimals_as_strings, budget_calculation_request
from app.api.budget_permissions import _MethodScope
from app.api.views import get_calculate_budget
from app.application.schedule import (
    MAX_DURATION_MONTHS,
    ScheduleError,
    ScheduleServiceRow,
    build_totals,
    distribute_value,
    even_distribution,
    first_of_month,
    schedule_months,
    validate_percentages,
)
from app.models import (
    Budget,
    BudgetComposition,
    BudgetSchedule,
    BudgetScheduleDistribution,
    BudgetService,
)
from security.authentication import ManifoldJWTAuthentication

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."


class HasBudgetScheduleScope(_MethodScope):
    """Alterar o cronograma é alterar o orçamento."""

    method_scopes = {
        "GET": "budgets:budgets:read",
        "PUT": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }


class DistributionSerializer(serializers.Serializer):
    service_id = serializers.IntegerField()
    percentages = serializers.ListField(
        child=serializers.DecimalField(max_digits=9, decimal_places=4),
        allow_empty=False,
    )


class ScheduleInputSerializer(serializers.Serializer):
    duration_months = serializers.IntegerField(min_value=1, max_value=MAX_DURATION_MONTHS)
    start_month = serializers.DateField(input_formats=["%Y-%m-%d", "%Y-%m"])
    distributions = DistributionSerializer(many=True, required=False)


def _load_budget(budget_id) -> Budget:
    return get_object_or_404(
        Budget.objects.prefetch_related(
            Prefetch(
                "services",
                queryset=BudgetService.objects.prefetch_related(
                    Prefetch(
                        "compositions",
                        queryset=BudgetComposition.objects.order_by("label"),
                    )
                ),
            )
        ),
        pk=budget_id,
    )


def _service_label(service: BudgetService) -> str:
    return f"{service.label} ({service.code})"


def _stored_percentages(schedule: BudgetSchedule) -> dict[int, tuple]:
    stored: dict[int, list] = {}
    for item in schedule.distributions.order_by("service_id", "month"):
        stored.setdefault(item.service_id, []).append(item.percentage)
    return {service_id: tuple(values) for service_id, values in stored.items()}


def _issue_data(issue) -> dict:
    return {
        "code": issue.code,
        "severity": issue.severity,
        "entity": issue.entity,
        "entity_id": issue.entity_id,
        "message": issue.message,
    }


def schedule_block(header, services, stored: dict, calculated, quantities: dict | None = None) -> dict:
    """Bloco "schedule" da resposta: meses, serviços (percentuais e valores)
    e totais. Usado pelo cronograma do orçamento e pelo do plano de trabalho
    (UC-12), que passa as quantidades do plano em `quantities`."""
    duration = header.duration_months
    calculated_services = (
        {service.id: service for service in calculated.services}
        if calculated is not None
        else {}
    )

    rows: list[ScheduleServiceRow] = []
    defaults: dict[int, bool] = {}
    for service in services:
        percentages = stored.get(service.pk)
        defaults[service.pk] = percentages is None or len(percentages) != duration
        if defaults[service.pk]:
            percentages = even_distribution(duration)

        total_value = None
        values = None
        result = calculated_services.get(str(service.pk))
        if result is not None:
            total_value = (
                result.total_price if result.total_price is not None else result.total_cost
            )
            values = distribute_value(total_value, percentages)

        rows.append(
            ScheduleServiceRow(
                service_id=service.pk,
                code=service.code,
                description=service.description,
                unit=service.unit,
                quantity=(quantities or {}).get(service.pk, service.quantity),
                total_value=total_value,
                percentages=tuple(percentages),
                values=values,
            )
        )

    totals = build_totals(rows, duration) if calculated is not None else None
    return {
        "duration_months": duration,
        "start_month": header.start_month.isoformat(),
        "updated_at": header.updated_at.isoformat(),
        "months": [
            {"number": m.number, "date": m.date.isoformat(), "label": m.label}
            for m in schedule_months(header.start_month, duration)
        ],
        "services": [
            {
                "service_id": row.service_id,
                "code": row.code,
                "description": row.description,
                "unit": row.unit,
                "quantity": row.quantity,
                "total_value": row.total_value,
                "percentages": list(row.percentages),
                "values": list(row.values) if row.values is not None else None,
                "default_distribution": defaults[row.service_id],
            }
            for row in rows
        ],
        "totals": totals_data(totals),
    }


def totals_data(totals) -> dict | None:
    if totals is None:
        return None
    return {
        "total_value": totals.total_value,
        "monthly_average": totals.monthly_average,
        "monthly_values": list(totals.monthly_values),
        "monthly_percentages": list(totals.monthly_percentages),
        "accumulated_values": list(totals.accumulated_values),
        "accumulated_percentages": list(totals.accumulated_percentages),
    }


def issue_data(issue) -> dict:
    return _issue_data(issue)


def _schedule_response(budget: Budget) -> Response:
    if budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
        # UC-12: o cronograma do orçamento é a soma dos cronogramas dos planos.
        from work_plans.schedule import aggregated_budget_schedule

        return Response(_decimals_as_strings(aggregated_budget_schedule(budget)))

    schedule = BudgetSchedule.objects.filter(budget=budget).first()
    if schedule is None:
        adopted = _plans_calendar_schedule(budget)
        if adopted is not None:
            return Response(_decimals_as_strings(adopted))
        return Response(
            {
                "budget_id": budget.pk,
                "budget_status": budget.status,
                "monetary_base_date": budget.monetary_base_date.isoformat(),
                "schedule": None,
                "issues": [],
            }
        )

    calculation_id, calculated, issues = get_calculate_budget().execute(
        budget_calculation_request(budget)
    )
    data = {
        "budget_id": budget.pk,
        "budget_status": budget.status,
        "calculation_id": calculation_id,
        "monetary_base_date": budget.monetary_base_date.isoformat(),
        "schedule": schedule_block(
            schedule, list(budget.services.all()), _stored_percentages(schedule), calculated
        ),
        "issues": [_issue_data(issue) for issue in issues],
    }
    return Response(_decimals_as_strings(data))


def _plans_calendar_schedule(budget: Budget) -> dict | None:
    """Quantidades digitadas e sem cronograma próprio: adota os meses e os
    percentuais da soma dos cronogramas dos planos, sobre os valores do
    orçamento (o total bate com o orçamento). Só leitura, como a soma.
    None se nenhum plano tem cronograma."""
    from types import SimpleNamespace

    from work_plans.schedule import aggregated_budget_schedule

    aggregated = aggregated_budget_schedule(budget)
    block = aggregated["schedule"]
    if block is None:
        return None
    header = SimpleNamespace(
        duration_months=block["duration_months"],
        start_month=date.fromisoformat(block["start_month"]),
        updated_at=SimpleNamespace(isoformat=lambda: block["updated_at"]),
    )
    # Serviço sem valor no plano (sem cálculo) fica com a distribuição uniforme.
    percentages = {
        row["service_id"]: tuple(row["percentages"])
        for row in block["services"]
        if sum(row["percentages"]) > 0
    }
    planned = {row["service_id"] for row in block["services"]}
    services = [service for service in budget.services.all() if service.pk in planned]
    calculation_id, calculated, issues = get_calculate_budget().execute(
        budget_calculation_request(budget)
    )
    return {
        **aggregated,
        "calculation_id": calculation_id,
        "plans_calendar": True,
        "schedule": schedule_block(header, services, percentages, calculated),
        "issues": [_issue_data(issue) for issue in issues] + aggregated["issues"],
    }


def _save_schedule(budget: Budget, payload: dict) -> None:
    duration = payload["duration_months"]
    start_month: date = first_of_month(payload["start_month"])
    services = {service.pk: service for service in budget.services.all()}

    received: dict[int, tuple] = {}
    for item in payload.get("distributions", []):
        service = services.get(item["service_id"])
        if service is None:
            raise ScheduleError(
                f"O serviço {item['service_id']} não pertence a este orçamento."
            )
        if service.pk in received:
            raise ScheduleError(
                f"O serviço {_service_label(service)} aparece mais de uma vez."
            )
        received[service.pk] = validate_percentages(
            item["percentages"], duration, _service_label(service)
        )

    schedule = BudgetSchedule.objects.filter(budget=budget).first()
    stored = _stored_percentages(schedule) if schedule is not None else {}

    final: dict[int, tuple] = {}
    for service_id in services:
        if service_id in received:
            final[service_id] = received[service_id]
        elif len(stored.get(service_id, ())) == duration:
            final[service_id] = stored[service_id]
        else:
            final[service_id] = even_distribution(duration)

    with transaction.atomic():
        schedule, _ = BudgetSchedule.objects.update_or_create(
            budget=budget,
            defaults={"duration_months": duration, "start_month": start_month},
        )
        schedule.distributions.all().delete()
        BudgetScheduleDistribution.objects.bulk_create(
            BudgetScheduleDistribution(
                schedule=schedule,
                service_id=service_id,
                month=month,
                percentage=percentage,
            )
            for service_id, percentages in final.items()
            for month, percentage in enumerate(percentages, start=1)
        )
        # update_or_create não muda updated_at quando nada muda no cabeçalho.
        schedule.save(update_fields=["updated_at"])


@api_view(["GET", "PUT", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetScheduleScope])
def budget_schedule(request, budget_id):
    budget = _load_budget(budget_id)

    if request.method == "GET":
        return _schedule_response(budget)

    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)

    if budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
        return Response(
            {"detail": "O cronograma deste orçamento é a soma dos cronogramas dos planos de trabalho: altere-os nos planos."},
            status=status.HTTP_409_CONFLICT,
        )

    if request.method == "DELETE":
        BudgetSchedule.objects.filter(budget=budget).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = ScheduleInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    try:
        _save_schedule(budget, serializer.validated_data)
    except ScheduleError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    return _schedule_response(budget)
