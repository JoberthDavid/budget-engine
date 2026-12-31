"""Administração local do orçamento (conservação rodoviária).

Ficam gravados só os dados informados; as quantidades de referência saem
das tabelas do manual (domain/reference.py) a cada leitura.
"""

from django.core.validators import MinValueValidator
from django.db import models

from app.models import Budget, BudgetService

KM = {"max_digits": 12, "decimal_places": 3, "validators": [MinValueValidator(0)]}
MONTHLY = {"max_digits": 14, "decimal_places": 6, "validators": [MinValueValidator(0)]}


class LocalAdministration(models.Model):
    class WorkersSource(models.TextChoices):
        ESTIMATE = "ESTIMATE", "Estimada pelas horas do orçamento"
        MANUAL = "MANUAL", "Digitada"

    class WorkersBasis(models.TextChoices):
        MEAN = "MEAN", "Média mensal"
        PEAK = "PEAK", "Pico do histograma"

    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="local_administration")
    # km de faixa: extensão × 2 + pista dupla × 2 + terceiras faixas, ou o digitado.
    dual_carriageway_km = models.DecimalField(**KM, default=0)
    third_lane_km = models.DecimalField(**KM, default=0)
    manual_lane_km = models.DecimalField(**KM, null=True, blank=True)
    # Mão de obra ordinária, para a segurança do trabalho.
    workers_source = models.CharField(
        max_length=10, choices=WorkersSource.choices, default=WorkersSource.ESTIMATE
    )
    manual_workers = models.DecimalField(
        max_digits=9, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)]
    )
    workers_basis = models.CharField(max_length=4, choices=WorkersBasis.choices, default=WorkersBasis.MEAN)
    estimated_workers = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    estimated_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "local_administrations"

    def __str__(self):
        return f"Administração local do orçamento {self.budget_id}"


class LocalAdministrationAdjustment(models.Model):
    """Quantidade mensal ou código trocado numa linha de referência."""

    administration = models.ForeignKey(LocalAdministration, on_delete=models.CASCADE, related_name="adjustments")
    key = models.CharField(max_length=30)
    quantity = models.DecimalField(**MONTHLY, null=True, blank=True)
    substitute_code = models.CharField(max_length=20, blank=True, default="")
    justification = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        db_table = "local_administration_adjustments"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["administration", "key"], name="unique_local_administration_adjustment"),
        ]

    def __str__(self):
        return f"{self.administration_id}: {self.key}"


class LocalAdministrationExtra(models.Model):
    """Função ou veículo do manual fora da referência de conservação."""

    administration = models.ForeignKey(LocalAdministration, on_delete=models.CASCADE, related_name="extras")
    code = models.CharField(max_length=20)
    quantity = models.DecimalField(**MONTHLY)
    justification = models.CharField(max_length=500)

    class Meta:
        db_table = "local_administration_extras"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["administration", "code"], name="unique_local_administration_extra"),
        ]

    def __str__(self):
        return f"{self.administration_id}: {self.code} × {self.quantity}"


class LocalAdministrationControl(models.Model):
    """Serviço do orçamento associado a uma família do manual (controle
    tecnológico ou manejo florestal)."""

    administration = models.ForeignKey(LocalAdministration, on_delete=models.CASCADE, related_name="controls")
    service = models.ForeignKey(BudgetService, on_delete=models.CASCADE, related_name="+")
    family = models.CharField(max_length=10)
    # Unidade do serviço → unidade da família (ex.: t por m³).
    conversion_factor = models.DecimalField(max_digits=16, decimal_places=6, default=1)
    # Só no manejo florestal (Equação 16).
    hourly_production = models.DecimalField(max_digits=16, decimal_places=6, null=True, blank=True)

    class Meta:
        db_table = "local_administration_controls"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["administration", "service", "family"], name="unique_local_administration_control"
            ),
        ]

    def __str__(self):
        return f"{self.administration_id}: {self.service_id} → {self.family}"


class LocalAdministrationComposition(models.Model):
    """Composição própria da administração local, uma por orçamento."""

    budget = models.OneToOneField(
        Budget, on_delete=models.CASCADE, related_name="local_administration_composition"
    )
    main = models.ForeignKey("own_items.OwnItem", on_delete=models.CASCADE, related_name="+")
    service = models.ForeignKey(BudgetService, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "local_administration_compositions"

    def __str__(self):
        return f"{self.budget_id}: {self.main_id}"
