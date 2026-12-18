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
        # 13, passo 3: cópia do SICRO feita ao finalizar; reabrir apaga.
        FINALIZATION = "FINALIZATION", "Finalização"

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

    source = models.CharField(max_length=12, choices=Source.choices, default=Source.MANUAL)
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


class BudgetCompositionStructure(models.Model):
    """Estrutura de composição do orçamento (13, passo 2).

    Cópia da composição do SICRO, feita quando o usuário a altera no
    orçamento: cabeçalho (produção, FIC) e itens. Vale para o orçamento
    inteiro: uma auxiliar alterada muda todas as composições que a usam.
    sicro_data guarda a estrutura original, para mostrar o que mudou.
    """

    class Source(models.TextChoices):
        USER = "USER", "Usuário"
        # 13, passo 3: cópia do SICRO feita ao finalizar; reabrir apaga.
        FINALIZATION = "FINALIZATION", "Finalização"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="composition_structures")
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.USER)
    code = models.CharField(max_length=20)
    # Data-base da estrutura (analítico do mês) de onde veio a cópia; o
    # cálculo só a usa nas composições do orçamento com a mesma data-base.
    reference_base_date = models.DateField()
    composition_group = models.CharField(max_length=10, blank=True, default="")
    description = models.CharField(max_length=500, blank=True, default="")
    unit = models.CharField(max_length=30, blank=True, default="")
    production = models.DecimalField(max_digits=20, decimal_places=7)
    fic = models.DecimalField(max_digits=20, decimal_places=7, default=0)
    sicro_data = models.JSONField(default=dict)
    justification = models.TextField(blank=True, default="")

    updated_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_composition_structure"
        ordering = ["code", "reference_base_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["budget", "code", "reference_base_date"],
                name="unique_budget_composition_structure",
            ),
        ]

    def __str__(self):
        return f"{self.code} ({self.reference_base_date})"


class BudgetCompositionStructureItem(models.Model):
    """Item da estrutura: insumo (EQ, MO, MA), composição auxiliar (AX),
    tempo fixo (TF) ou transporte (LN, RP, PV, FO)."""

    GROUPS = ("EQ", "MO", "MA", "AX", "TF", "LN", "RP", "PV", "FO")

    structure = models.ForeignKey(BudgetCompositionStructure, on_delete=models.CASCADE, related_name="items")
    position = models.PositiveIntegerField(default=0)
    input_group = models.CharField(max_length=2, choices=[(group, group) for group in GROUPS])
    code = models.CharField(max_length=20)
    description = models.CharField(max_length=500, blank=True, default="")
    unit = models.CharField(max_length=30, blank=True, default="")
    quantity = models.DecimalField(max_digits=20, decimal_places=7, validators=[MinValueValidator(0)])
    # Equipamento: fração de utilização produtiva (0 a 1).
    input_use = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    proprietary_item = models.CharField(max_length=50, blank=True, default="")

    class Meta:
        db_table = "budget_composition_structure_item"
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.input_group} {self.code} × {self.quantity}"


class BudgetFinalization(models.Model):
    """Finalização do orçamento (13, passo 3).

    Ao finalizar, o orçamento copia do SICRO todos os valores de insumo e
    todas as estruturas de composição que o cálculo usa (source
    FINALIZATION) e guarda o resultado calculado com essas cópias. O
    finalizado lê o resultado guardado e, onde recalcula (cronograma, curva
    ABC, detalhe da composição), usa as cópias: mudar o pricebook não muda
    o finalizado. Reabrir apaga as cópias e este registro; o que o usuário
    gravou no orçamento fica.
    """

    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="finalization")
    finalized_at = models.DateTimeField(auto_now_add=True)
    finalized_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    # Totais calculados antes das cópias (SICRO do dia) e com elas.
    total_cost_before = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    total_cost = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    total_price = models.DecimalField(max_digits=20, decimal_places=2, null=True, blank=True)
    input_values_copied = models.PositiveIntegerField(default=0)
    structures_copied = models.PositiveIntegerField(default=0)
    # Itens AX/TF/transporte que o SICRO não tem como composição.
    missing_structures = models.JSONField(default=list)
    # Resposta do cálculo do orçamento e de cada plano de trabalho ({id: resposta}).
    result = models.JSONField(default=dict)
    plans = models.JSONField(default=dict)

    class Meta:
        db_table = "budget_finalization"

    def __str__(self):
        return f"Orçamento {self.budget_id} finalizado em {self.finalized_at:%d/%m/%Y}"


class BudgetInputSubstitution(models.Model):
    """Cotações: insumo novo que substitui um item do SICRO no orçamento.

    Vale em todas as composições do orçamento, inclusive dentro das
    atividades auxiliares. Equipamento, material e mão de obra: o valor
    cotado entra no lugar do valor do SICRO e a linha mostra o código e a
    descrição do substituto, com a quantidade da composição. Atividade
    auxiliar: a auxiliar do SICRO vira um preço fechado (R$ por unidade da
    auxiliar), sem estrutura.

    Valores na unidade do item do SICRO e na data-base do orçamento.
    """

    class Group(models.TextChoices):
        EQUIPMENT = "EQ", "Equipamento"
        MATERIAL = "MA", "Material"
        LABOR = "MO", "Mão de obra"
        AUXILIARY = "AX", "Atividade auxiliar"

    class Source(models.TextChoices):
        QUOTATION = "QUOTATION", "Cotação"
        # Material asfáltico: preço da ANP reajustado + ICMS, recalculado a
        # cada cálculo pela tela de materiais asfálticos (value fica vazio).
        ASPHALT = "ASPHALT", "Materiais asfálticos"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="input_substitutions")
    group = models.CharField(max_length=2, choices=Group.choices)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.QUOTATION)

    # Item do SICRO substituído.
    sicro_code = models.CharField(max_length=20)
    sicro_description = models.CharField(max_length=500, blank=True, default="")
    sicro_unit = models.CharField(max_length=30, blank=True, default="")

    # Insumo novo.
    code = models.CharField(max_length=20)
    description = models.CharField(max_length=250)
    # Material, mão de obra e auxiliar; equipamento usa os dois abaixo.
    value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)])
    productive_value = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)]
    )
    unproductive_value = models.DecimalField(
        max_digits=20, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)]
    )

    # Origem da cotação (informativo).
    supplier = models.CharField(max_length=200, blank=True, default="")
    quoted_at = models.DateField(null=True, blank=True)
    source_document = models.CharField(max_length=500, blank=True, default="")
    justification = models.TextField(blank=True, default="")

    updated_by_user_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_input_substitution"
        ordering = ["group", "sicro_code"]
        constraints = [
            models.UniqueConstraint(fields=["budget", "sicro_code"], name="unique_budget_substituted_item"),
            models.UniqueConstraint(fields=["budget", "code"], name="unique_budget_substitute_code"),
        ]

    def clean(self):
        if self.source == self.Source.ASPHALT:
            if self.group != self.Group.MATERIAL:
                raise ValidationError({"group": "Material asfáltico substitui só material."})
        elif self.group == self.Group.EQUIPMENT:
            if self.productive_value is None or self.unproductive_value is None:
                raise ValidationError(
                    {"productive_value": "Equipamento: informe os custos horários produtivo e improdutivo."}
                )
        elif self.value is None:
            raise ValidationError({"value": "Informe o valor cotado."})
        if self.code == self.sicro_code:
            raise ValidationError({"code": "O código do insumo novo precisa ser diferente do item do SICRO."})

    def __str__(self):
        return f"{self.sicro_code} → {self.code}"
