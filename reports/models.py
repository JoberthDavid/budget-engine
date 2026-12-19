from django.db import models

from app.models import Budget


class BudgetReport(models.Model):
    """Relatório de um orçamento (planilha XLSX), gerado em segundo plano.

    O pedido guarda as seções escolhidas; a geração calcula o orçamento,
    as composições (principais e auxiliares) e as telas pedidas, monta o
    arquivo e o guarda aqui. Ver reports/collect.py e reports/xlsx.py."""

    class Format(models.TextChoices):
        XLSX = "XLSX", "Planilha (XLSX)"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Na fila"
        RUNNING = "RUNNING", "Gerando"
        DONE = "DONE", "Pronto"
        FAILED = "FAILED", "Falhou"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="reports")
    format = models.CharField(max_length=10, choices=Format.choices, default=Format.XLSX)
    sections = models.JSONField(default=list)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    # Etapa atual ("Composições: 12 de 40") ou o motivo da falha.
    progress = models.CharField(max_length=255, blank=True, default="")
    # Avisos da geração (seção que não saiu, composição que não calculou).
    messages = models.JSONField(default=list)
    filename = models.CharField(max_length=200, blank=True, default="")
    content = models.BinaryField(null=True, blank=True, editable=False)
    size = models.PositiveIntegerField(default=0)
    composition_count = models.PositiveIntegerField(default=0)
    created_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "budget_reports"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.budget_id}: {self.status} {self.created_at:%Y-%m-%d %H:%M}"
