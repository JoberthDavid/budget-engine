"""FIT do orçamento (UC-9): método, trechos e centros urbanos.

As composições sujeitas ao FIT são marcadas uma a uma numa tabela própria,
com relacionamento 1:1 com BudgetComposition.

O cálculo está em fit/domain/calculation.py. Sem registro (ou sem
trechos), o orçamento não tem FIT e as composições saem como na
referência do SICRO.
"""

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from app.models import Budget
from fit.domain import calculation


class BudgetFit(models.Model):
    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="fit")
    # Forma de cálculo (há uma segunda, mais atual, a incluir).
    method = models.CharField(
        max_length=40,
        choices=list(calculation.METHODS.items()),
        default=calculation.METHOD_DNIT_2017,
    )
    # Ano da contagem de tráfego (VMD) e ano para o qual ela é projetada.
    base_year = models.PositiveSmallIntegerField()
    target_year = models.PositiveSmallIntegerField()
    growth_rate = models.DecimalField(
        max_digits=6,
        decimal_places=4,
        default=calculation.DEFAULT_GROWTH_RATE,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_fits"

    def __str__(self):
        return f"FIT do orçamento {self.budget_id}"


class FitStretch(models.Model):
    fit = models.ForeignKey(BudgetFit, on_delete=models.CASCADE, related_name="stretches")
    position = models.PositiveIntegerField()
    snv = models.CharField(max_length=20)
    start = models.CharField(max_length=200, blank=True, default="")
    end = models.CharField(max_length=200, blank=True, default="")
    length_km = models.DecimalField(max_digits=10, decimal_places=3)
    base_vmd = models.PositiveIntegerField()

    class Meta:
        db_table = "budget_fit_stretches"
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.snv} ({self.length_km} km)"


class FitUrbanCenter(models.Model):
    fit = models.ForeignKey(BudgetFit, on_delete=models.CASCADE, related_name="urban_centers")
    position = models.PositiveIntegerField()
    city = models.CharField(max_length=120)
    perimeter_km = models.DecimalField(max_digits=10, decimal_places=3)
    # Interferência do centro: de 0 a 5%.
    factor = models.DecimalField(
        max_digits=6,
        decimal_places=4,
        default=calculation.DEFAULT_URBAN_FACTOR,
        validators=[MinValueValidator(0), MaxValueValidator(calculation.URBAN_FACTOR_MAX)],
    )

    class Meta:
        db_table = "budget_fit_urban_centers"
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.city} ({self.perimeter_km} km)"



class BudgetCompositionFit(models.Model):
    """Configuração compartilhada de incidência do FIT por composição do orçamento."""

    composition = models.OneToOneField(
        "app.BudgetComposition",
        on_delete=models.CASCADE,
        related_name="fit_configuration",
    )
    applies = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_composition_fits"

    def __str__(self):
        return f"FIT da composição {self.composition_id}: {self.applies}"
