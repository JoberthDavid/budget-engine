"""Relatórios do orçamento (planilha XLSX).

POST   budgets/<id>/reports        {"sections": [...]} -> 202, gera em segundo plano
GET    budgets/<id>/reports        últimos relatórios do orçamento
GET    reports/<id>                status e andamento
GET    reports/<id>/file           arquivo em base64 (o gateway só repassa JSON)
DELETE reports/<id>

Gerar um relatório só lê o orçamento: o Revisor também pode (escopo de
leitura em todos os métodos).
"""

import base64

from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import _MethodScope
from app.models import Budget
from reports import runner
from reports.collect import SECTION_LABELS, SECTIONS, normalize_sections
from reports.models import BudgetReport
from reports.xlsx import CONTENT_TYPE
from security.authentication import ManifoldJWTAuthentication

LIST_LIMIT = 20
# Relatórios guardados por orçamento; os mais antigos saem.
KEEP = 10
READ = "budgets:budgets:read"


class HasReportScope(_MethodScope):
    method_scopes = {"GET": READ, "POST": READ, "DELETE": READ}


class ReportRequestSerializer(serializers.Serializer):
    sections = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True)


def _user_id(request):
    subject = str((request.auth or {}).get("sub") or "") if isinstance(request.auth, dict) else ""
    raw = subject.removeprefix("user:")
    return int(raw) if raw.isdigit() else None


def report_data(report: BudgetReport) -> dict:
    return {
        "id": report.pk,
        "budget_id": report.budget_id,
        "format": report.format,
        "sections": report.sections,
        "status": report.status,
        "status_label": report.get_status_display(),
        "progress": report.progress,
        "messages": report.messages,
        "filename": report.filename,
        "size": report.size,
        "composition_count": report.composition_count,
        "created_by_user_id": report.created_by_user_id,
        "created_at": report.created_at.isoformat(),
        "started_at": report.started_at.isoformat() if report.started_at else None,
        "finished_at": report.finished_at.isoformat() if report.finished_at else None,
    }


def _prune(budget: Budget) -> None:
    keep = list(BudgetReport.objects.filter(budget=budget).values_list("pk", flat=True)[:KEEP])
    BudgetReport.objects.filter(budget=budget).exclude(pk__in=keep).exclude(
        status__in=[BudgetReport.Status.PENDING, BudgetReport.Status.RUNNING]
    ).delete()


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasReportScope])
def budget_reports(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    runner.expire_stale(budget.pk)

    if request.method == "GET":
        reports = BudgetReport.objects.filter(budget=budget).defer("content")[:LIST_LIMIT]
        return Response(
            {
                "budget_id": budget.pk,
                "sections": [{"code": code, "label": SECTION_LABELS[code]} for code in SECTIONS],
                "reports": [report_data(report) for report in reports],
            }
        )

    serializer = ReportRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    try:
        sections = normalize_sections(serializer.validated_data.get("sections"))
    except ValueError as exc:
        return Response({"sections": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)

    running = BudgetReport.objects.filter(
        budget=budget, status__in=[BudgetReport.Status.PENDING, BudgetReport.Status.RUNNING]
    ).first()
    if running is not None:
        return Response(
            {"detail": "Já há um relatório sendo gerado para este orçamento.", "report": report_data(running)},
            status=status.HTTP_409_CONFLICT,
        )

    report = BudgetReport.objects.create(budget=budget, sections=sections, created_by_user_id=_user_id(request))
    _prune(budget)
    runner.start(report)
    report.refresh_from_db()
    return Response(report_data(report), status=status.HTTP_202_ACCEPTED)


@api_view(["GET", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasReportScope])
def report_detail(request, report_id):
    report = get_object_or_404(BudgetReport.objects.defer("content"), pk=report_id)
    if request.method == "DELETE":
        report.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    return Response(report_data(report))


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasReportScope])
def report_file(request, report_id):
    report = get_object_or_404(BudgetReport, pk=report_id)
    if report.status != BudgetReport.Status.DONE or not report.content:
        return Response({"detail": "O relatório ainda não está pronto."}, status=status.HTTP_409_CONFLICT)
    return Response(
        {
            "filename": report.filename,
            "content_type": CONTENT_TYPE,
            "size": report.size,
            "content_base64": base64.b64encode(bytes(report.content)).decode("ascii"),
        }
    )
