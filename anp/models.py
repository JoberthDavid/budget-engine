"""Vínculo dos materiais asfálticos do SICRO com os produtos da ANP.

Feito pelo usuário, por orçamento: cada material asfáltico do SICRO
(código, descrição e unidade copiados do pricebook-engine no momento do
vínculo) aponta para um produto da ANP (id e nome do AsphaltProduct do
pricebook-engine). O cálculo dos materiais asfálticos (app asphalt) é feito
por produto da ANP; o preço do material do SICRO nas composições sai do
produto vinculado, convertido para a unidade do SICRO.

A tabela material SICRO ↔ produto ANP do pricebook-engine só sugere o
vínculo; não entra no cálculo.
"""

from django.db import models

from app.models import Budget


class BudgetAnpMaterial(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="anp_materials")
    sicro_code = models.CharField(max_length=20)
    sicro_description = models.CharField(max_length=255, blank=True, default="")
    sicro_unit = models.CharField(max_length=10, blank=True, default="t")
    # Id do AsphaltProduct (app anp do pricebook-engine) e o nome dele.
    anp_product_id = models.PositiveIntegerField()
    anp_product_name = models.CharField(max_length=200, blank=True, default="")
    updated_by_user_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "anp_budget_materials"
        ordering = ["sicro_code"]
        constraints = [
            models.UniqueConstraint(fields=["budget", "sicro_code"], name="unique_anp_budget_material"),
        ]

    def __str__(self):
        return f"{self.budget_id}: {self.sicro_code} → ANP {self.anp_product_id}"
