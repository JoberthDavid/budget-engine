"""UC-12: planos de trabalho do orçamento.

O plano não tem estrutura própria: mede os serviços do orçamento (grupos,
serviços e composições continuam no app). Guarda, por serviço, como a
quantidade é obtida (inventário × esforço, ou quantidade direta) e tem um
cronograma próprio (1:1). Com o orçamento em quantity_source=WORK_PLANS, a
quantidade de cada serviço do orçamento é a soma dos planos.
"""

from django.db import models


class WorkPlan(models.Model):
    class Mode(models.TextChoices):
        INDEPENDENT = "INDEPENDENT", "Medições próprias"
        # Usa as medições de outro plano (ex.: o mesmo trabalho no ano seguinte).
        REPEAT = "REPEAT", "Repete outro plano"

    budget = models.ForeignKey("app.Budget", on_delete=models.CASCADE, related_name="work_plans")
    name = models.CharField(max_length=120)
    start_date = models.DateField()
    end_date = models.DateField()
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.INDEPENDENT)
    source_plan = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="repeated_by"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "work_plans"
        ordering = ["start_date", "name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["budget", "name"], name="unique_work_plan_name"),
        ]

    def __str__(self):
        return self.name


class WorkPlanService(models.Model):
    """Medição de um serviço do orçamento num plano."""

    class QuantityMode(models.TextChoices):
        INVENTORY_X_EFFORT = "INVENTORY_X_EFFORT", "Inventário × nível de esforço"
        DIRECT = "DIRECT", "Quantidade direta"

    class EffortSource(models.TextChoices):
        MANUAL = "MANUAL", "Digitado"
        NER = "NER", "NER do orçamento"

    plan = models.ForeignKey(WorkPlan, on_delete=models.CASCADE, related_name="services")
    service = models.ForeignKey("app.BudgetService", on_delete=models.CASCADE, related_name="work_plan_items")
    quantity_mode = models.CharField(
        max_length=20, choices=QuantityMode.choices, default=QuantityMode.INVENTORY_X_EFFORT
    )
    inventory_quantity = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    inventory_unit = models.CharField(max_length=20, blank=True, default="")
    effort_source = models.CharField(max_length=6, choices=EffortSource.choices, default=EffortSource.MANUAL)
    effort_level = models.DecimalField(max_digits=20, decimal_places=6, default=0)
    effort_unit = models.CharField(max_length=30, blank=True, default="")
    direct_quantity = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    # Calculada (inventário × esforço ou direta) e gravada a cada mudança.
    quantity = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    justification = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "work_plan_services"
        ordering = ["service_id"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "service"], name="unique_work_plan_service"),
        ]

    def __str__(self):
        return f"{self.plan_id}/{self.service_id}: {self.quantity}"


class WorkPlanSchedule(models.Model):
    """Cronograma do plano (1:1), como o do orçamento (UC-06)."""

    plan = models.OneToOneField(WorkPlan, on_delete=models.CASCADE, related_name="schedule")
    duration_months = models.PositiveSmallIntegerField()
    # Sempre o primeiro dia do mês de início.
    start_month = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "work_plan_schedules"

    def __str__(self):
        return f"Cronograma do plano {self.plan_id}"


class WorkPlanScheduleDistribution(models.Model):
    """Percentual de execução de um serviço do orçamento num mês do plano."""

    schedule = models.ForeignKey(WorkPlanSchedule, on_delete=models.CASCADE, related_name="distributions")
    service = models.ForeignKey(
        "app.BudgetService", on_delete=models.CASCADE, related_name="work_plan_distributions"
    )
    month = models.PositiveSmallIntegerField()
    percentage = models.DecimalField(max_digits=7, decimal_places=4)

    class Meta:
        db_table = "work_plan_schedule_distributions"
        ordering = ["service_id", "month"]
        constraints = [
            models.UniqueConstraint(
                fields=["schedule", "service", "month"], name="unique_work_plan_schedule_month"
            ),
        ]


class WorkPlanCompositionFit(models.Model):
    """Indica se uma composição recebe FIT em um plano específico."""

    plan = models.ForeignKey(WorkPlan, on_delete=models.CASCADE, related_name="composition_fit_flags")
    composition = models.ForeignKey(
        "app.BudgetComposition", on_delete=models.CASCADE, related_name="work_plan_fit_flags"
    )

    class Meta:
        db_table = "work_plan_composition_fit"
        constraints = [
            models.UniqueConstraint(fields=["plan", "composition"], name="unique_work_plan_composition_fit"),
        ]
