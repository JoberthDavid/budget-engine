"""Valores de insumo do orçamento (13, passo 1).

O orçamento guarda só os insumos cujo valor ele muda; o resto continua
vindo do SICRO (pricebook-engine). O valor gravado vale para todas as
composições do orçamento, e o composition-engine o usa no lugar do
SICRO. Equipamento tem dois valores (produtivo e improdutivo): a linha diz
qual deles muda.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from app.models import Budget


class BudgetInputValue(models.Model):
    class Group(models.TextChoices):
        MATERIAL = "MA", "Material"
        LABOR = "MO", "Mão de obra"
        EQUIPMENT = "EQ", "Equipamento"

    class Classification(models.TextChoices):
        NONE = "", "—"
        PRODUCTIVE = "PR", "Produtivo"
        UNPRODUCTIVE = "IM", "Improdutivo"

    class Source(models.TextChoices):
        MANUAL = "MANUAL", "Informado"
        QUOTATION = "QUOTATION", "Cotação"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="input_values")
    code = models.CharField(max_length=20)
    group = models.CharField(max_length=2, choices=Group.choices)
    classification = models.CharField(max_length=2, choices=Classification.choices, blank=True, default="")
    description = models.CharField(max_length=250, blank=True, default="")
    unit = models.CharField(max_length=30, blank=True, default="")

    # Valor usado no orçamento, na unidade do SICRO e na data-base
    # monetária do orçamento.
    value = models.DecimalField(max_digits=20, decimal_places=4, validators=[MinValueValidator(0)])
    # Valor do SICRO quando a linha foi gravada (referência; só material).
    sicro_value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)

    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)
    budget_quotation = models.ForeignKey(
        "quotations.BudgetQuotation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="input_values",
    )
    justification = models.TextField(blank=True, default="")

    updated_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_input_value"
        ordering = ["group", "code", "classification"]
        constraints = [
            models.UniqueConstraint(
                fields=["budget", "code", "classification"],
                name="unique_budget_input_value",
            ),
        ]

    def clean(self):
        if self.group == self.Group.EQUIPMENT and not self.classification:
            raise ValidationError({"classification": "Equipamento: informe produtivo (PR) ou improdutivo (IM)."})
        if self.group != self.Group.EQUIPMENT and self.classification:
            raise ValidationError({"classification": "Só equipamento tem classificação produtivo/improdutivo."})

    def __str__(self):
        suffix = f" ({self.classification})" if self.classification else ""
        return f"{self.code}{suffix} = {self.value}"
