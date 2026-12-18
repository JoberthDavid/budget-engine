"""PATO — Plano Anual de Trabalho e Orçamento (UC-12).

A estrutura (grupos, serviços e composições com fator) é a do orçamento.
O PATO guarda os planos anuais e, em cada um, a medição de cada serviço:
inventário × nível de esforço (ou quantidade direta). O nível de esforço
pode vir do NER do orçamento (roçada, UC-4). O cálculo está em
annual_plans/domain.py.
"""

from django.db import models

from app.models import Budget, BudgetService


class AnnualWorkPlan(models.Model):
    class Mode(models.TextChoices):
        INDEPENDENT = "INDEPENDENT", "Independente"
        # Repete as medições de outro plano (lidas dele, não copiadas).
        REPEAT = "REPEAT", "Repetição"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="annual_plans")
    year = models.PositiveSmallIntegerField()
    start_date = models.DateField()
    end_date = models.DateField()
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.INDEPENDENT)
    source_plan = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="repeated_by"
    )
    # Última vez que as quantidades do plano foram gravadas no orçamento.
    applied_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "annual_work_plans"
        ordering = ["year", "id"]
        constraints = [
            models.UniqueConstraint(fields=["budget", "year"], name="unique_budget_annual_plan_year"),
        ]

    def __str__(self):
        return f"PATO {self.year} do orçamento {self.budget_id}"


class ServicePlan(models.Model):
    class QuantityMode(models.TextChoices):
        INVENTORY_X_EFFORT = "INVENTORY_X_EFFORT", "Inventário × nível de esforço"
        DIRECT = "DIRECT", "Quantidade direta"

    class EffortSource(models.TextChoices):
        MANUAL = "MANUAL", "Informado"
        NER = "NER", "NER do orçamento"

    plan = models.ForeignKey(AnnualWorkPlan, on_delete=models.CASCADE, related_name="service_plans")
    service = models.ForeignKey(BudgetService, on_delete=models.CASCADE, related_name="annual_plans")
    quantity_mode = models.CharField(
        max_length=30, choices=QuantityMode.choices, default=QuantityMode.INVENTORY_X_EFFORT
    )
    inventory_quantity = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    inventory_unit = models.CharField(max_length=20, blank=True, default="")
    effort_source = models.CharField(max_length=10, choices=EffortSource.choices, default=EffortSource.MANUAL)
    effort_level = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    effort_unit = models.CharField(max_length=30, blank=True, default="")
    direct_quantity = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    justification = models.TextField(blank=True, default="")

    class Meta:
        db_table = "annual_work_plan_services"
        ordering = ["service__group__position", "service__label", "service_id"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "service"], name="unique_annual_plan_service"),
        ]

    def __str__(self):
        return f"{self.plan} · {self.service.code}"
