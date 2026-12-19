"""Mobilização e desmobilização de equipamentos do orçamento (UC-16).

A lista de equipamentos sai das composições do orçamento; aqui ficam só o
que o usuário informa: a rota da base até a obra, as velocidades, o tempo
de carga e descarga e, por equipamento, a quantidade, o modo e o
transportador. Sem registro, valem os padrões (domain/calculation.py).
"""

from django.db import models

from app.models import Budget
from mobilization.domain import calculation
from occurrences.models import SupplierLocation

KM = {"max_digits": 12, "decimal_places": 3, "default": 0}


def _speed(via):
    return {"max_digits": 6, "decimal_places": 2, "default": calculation.DEFAULT_SPEEDS[via]}


class BudgetMobilization(models.Model):
    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="mobilization")
    origin = models.CharField(max_length=200, blank=True, default="")
    # Base ou canteiro cadastrado nas ocorrências (UC-15), opcional.
    supplier_location = models.ForeignKey(
        SupplierLocation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mobilizations",
    )
    destination = models.CharField(max_length=200, blank=True, default="")
    km_ln = models.DecimalField(**KM)
    km_rp = models.DecimalField(**KM)
    km_pv = models.DecimalField(**KM)
    speed_ln = models.DecimalField(**_speed("LN"))
    speed_rp = models.DecimalField(**_speed("RP"))
    speed_pv = models.DecimalField(**_speed("PV"))
    loading_hours = models.DecimalField(max_digits=8, decimal_places=4, default=0)
    default_transporter_code = models.CharField(max_length=20, default=calculation.DEFAULT_TRANSPORTER)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_mobilizations"

    def __str__(self):
        return f"Mobilização do orçamento {self.budget_id}"


class MobilizationEquipment(models.Model):
    class Mode(models.TextChoices):
        TRANSPORTED = calculation.TRANSPORTED, "Em conjunto transportador"
        SELF_PROPELLED = calculation.SELF_PROPELLED, "Por meios próprios"
        EXCLUDED = calculation.EXCLUDED, "Fora da mobilização"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="mobilization_equipments")
    equipment_code = models.CharField(max_length=20)
    quantity = models.PositiveIntegerField(default=1)
    mode = models.CharField(max_length=20, choices=Mode.choices)
    # Vazio = o transportador padrão do orçamento.
    transporter_code = models.CharField(max_length=20, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_mobilization_equipments"
        constraints = [
            models.UniqueConstraint(fields=["budget", "equipment_code"], name="unique_mobilization_equipment"),
        ]

    def __str__(self):
        return f"{self.budget_id}: {self.equipment_code} × {self.quantity}"


class MobilizationComposition(models.Model):
    """Composição própria da mobilização, criada ao gravar a tela.

    Uma por orçamento: os veículos autopropelidos e os transportadores,
    com as horas de ida e volta (mobilização + desmobilização) ao custo
    horário produtivo. Entra num serviço do orçamento com quantidade 1 e
    fator 1 e, havendo planos de trabalho, com 1 no primeiro plano."""

    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="mobilization_composition")
    main = models.ForeignKey("own_items.OwnItem", on_delete=models.CASCADE, related_name="+")
    service = models.ForeignKey(
        "app.BudgetService", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_mobilization_compositions"

    def __str__(self):
        return f"{self.budget_id}: {self.main_id}"
