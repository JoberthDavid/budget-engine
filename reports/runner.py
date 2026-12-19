"""Geração do relatório em segundo plano.

O gateway corta a chamada em 120 s e um relatório com muitas composições
leva mais que isso: o pedido grava o BudgetReport e responde 202; uma
thread calcula, monta a planilha e grava o arquivo. A tela consulta o
status até ficar pronto. Nos testes (REPORTS_RUN_INLINE) roda na hora.
"""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, connection
from django.utils import timezone

from reports import collect, xlsx
from reports.models import BudgetReport

logger = logging.getLogger(__name__)

# Gerando há mais que isso: a thread morreu (reinício do serviço).
STALE_AFTER = timedelta(minutes=30)


def start(report: BudgetReport) -> None:
    if getattr(settings, "REPORTS_RUN_INLINE", False):
        generate(report.pk)
        return
    threading.Thread(target=_run, args=(report.pk,), daemon=True, name=f"report-{report.pk}").start()


def _run(report_id: int) -> None:
    close_old_connections()
    try:
        generate(report_id)
    finally:
        connection.close()


def _update(report_id: int, **fields) -> None:
    BudgetReport.objects.filter(pk=report_id).update(**fields)


def generate(report_id: int) -> None:
    report = BudgetReport.objects.select_related("budget__project").filter(pk=report_id).first()
    if report is None:
        return
    _update(report_id, status=BudgetReport.Status.RUNNING, started_at=timezone.now(), progress="Iniciando")

    def progress(text: str) -> None:
        _update(report_id, progress=text[:255])

    try:
        data = collect.collect(report.budget, list(report.sections), progress=progress)
        progress("Montando a planilha")
        content = xlsx.build(data)
    except Exception as exc:  # noqa: BLE001 - a falha fica no relatório
        logger.exception("Relatório %s falhou", report_id)
        _update(
            report_id,
            status=BudgetReport.Status.FAILED,
            progress=(str(exc) or exc.__class__.__name__)[:255],
            finished_at=timezone.now(),
        )
        return

    _update(
        report_id,
        status=BudgetReport.Status.DONE,
        progress="",
        messages=data.messages,
        content=content,
        size=len(content),
        filename=xlsx.filename(report.budget),
        composition_count=len(data.compositions),
        finished_at=timezone.now(),
    )


def expire_stale(budget_id: int) -> None:
    """Pedidos parados (serviço reiniciado no meio) viram falha."""
    limit = timezone.now() - STALE_AFTER
    BudgetReport.objects.filter(
        budget_id=budget_id,
        status__in=[BudgetReport.Status.PENDING, BudgetReport.Status.RUNNING],
        created_at__lt=limit,
    ).update(
        status=BudgetReport.Status.FAILED,
        progress="A geração foi interrompida (serviço reiniciado). Gere de novo.",
        finished_at=timezone.now(),
    )
