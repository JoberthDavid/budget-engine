"""Itens próprios (UC-19): insumos fora do SICRO.

O cadastro (código, descrição, unidade) é do domínio de quem criou: do
usuário (team_id nulo) ou da equipe. O item serve aos projetos desse
domínio: projeto pessoal usa os itens do dono; projeto de equipe, os da
equipe. O preço é de cada projeto (OwnItemPrice), com data e índice de
reajuste, e cada orçamento o leva até a sua data-base.
"""

from django.core.validators import MinValueValidator
from django.db import models

from app.models import Project


class OwnItem(models.Model):
    class Kind(models.TextChoices):
        MATERIAL = "MA", "Material"
        EQUIPMENT = "EQ", "Equipamento"
        LABOR = "MO", "Mão de obra"

    owner_user_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    team_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    kind = models.CharField(max_length=2, choices=Kind.choices)
    code = models.CharField(max_length=20)
    description = models.CharField(max_length=250)
    unit = models.CharField(max_length=30)
    # Material: t por unidade, para os transportes (UC-10) e a mobilização.
    unit_mass = models.DecimalField(
        max_digits=14, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(0)]
    )
    active = models.BooleanField(default=True)

    created_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    updated_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "own_item"
        ordering = ["kind", "code"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner_user_id", "code"],
                condition=models.Q(team_id__isnull=True),
                name="own_item_code_unique_per_owner",
            ),
            models.UniqueConstraint(
                fields=["team_id", "code"],
                condition=models.Q(team_id__isnull=False),
                name="own_item_code_unique_per_team",
            ),
        ]

    def __str__(self):
        return f"{self.code} {self.description}"


class OwnItemPrice(models.Model):
    """Preço de um item próprio num projeto, na data de referência.

    Material e mão de obra: value (R$/unidade; mão de obra em R$/h com
    encargos). Equipamento: custo horário produtivo e improdutivo.
    adjustment_index_id nulo: IGP-DI (padrão da cotação, UC-08).
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="own_item_prices")
    item = models.ForeignKey(OwnItem, on_delete=models.PROTECT, related_name="prices")
    price_date = models.DateField()
    adjustment_index_id = models.PositiveIntegerField(null=True, blank=True)
    value = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)]
    )
    productive_value = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)]
    )
    unproductive_value = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)]
    )
    source = models.TextField(blank=True, default="")

    updated_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "own_item_price"
        ordering = ["item__kind", "item__code"]
        constraints = [
            models.UniqueConstraint(fields=["project", "item"], name="own_item_price_unique_per_project"),
        ]

    def __str__(self):
        return f"{self.item.code} em {self.project_id}"
