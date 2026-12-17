"""Materiais asfálticos (UC-11).

- AsphaltOrigin: refinaria ou distribuidora (admin), com a UF que define o
  preço da ANP e o ICMS; pode fornecer só alguns materiais.
- AsphaltBudgetConfig: por orçamento, o BDI dos materiais asfálticos, a
  série do reajuste e o destino.
- AsphaltOriginRoute: por orçamento e origem, os km por tipo de via até a
  obra.

Os preços (ANP), o ICMS por UF e os custos de transporte não são gravados:
saem do pricebook-engine e do composition-engine a cada consulta.
"""

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models

from app.models import Budget

UFS = [
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA",
    "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip
KM = {"max_digits": 12, "decimal_places": 3, "default": 0, "validators": [MinValueValidator(0)]}


class AsphaltOrigin(models.Model):
    name = models.CharField("Nome", max_length=200)
    municipality = models.CharField("Município", max_length=120)
    uf = models.CharField("UF", max_length=2, choices=[(uf, uf) for uf in UFS])
    material_codes = models.JSONField(
        "Materiais SICRO fornecidos",
        default=list,
        blank=True,
        help_text='Códigos SICRO, por exemplo ["M0104", "M1946"]. Vazio: fornece todos os materiais asfálticos.',
    )
    active = models.BooleanField("Ativa", default=True)
    notes = models.TextField("Observações", blank=True, default="")

    class Meta:
        db_table = "asphalt_origins"
        verbose_name = "Origem de materiais asfálticos"
        verbose_name_plural = "Origens de materiais asfálticos"
        ordering = ["uf", "municipality", "name"]

    def __str__(self):
        return f"{self.name} - {self.municipality}/{self.uf}"

    def clean(self):
        codes = self.material_codes or []
        if not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
            raise ValidationError({"material_codes": 'Informe uma lista de códigos, por exemplo ["M0104"].'})
        self.material_codes = sorted({code.strip().upper() for code in codes if code.strip()})


class AsphaltBudgetConfig(models.Model):
    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="asphalt_config")
    # Um dos BDIs vinculados ao orçamento (o diferenciado de fornecimento
    # de materiais, por exemplo). Sem ele, não há preço posto na obra.
    budget_bdi = models.ForeignKey(
        "bdi.BudgetBDI", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Série de índices do pricebook-engine; vazio = IGP-DI.
    adjustment_index_id = models.PositiveIntegerField(null=True, blank=True)
    destination = models.CharField(max_length=200, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "asphalt_budget_configs"

    def __str__(self):
        return f"Orçamento {self.budget_id}"


class AsphaltOriginRoute(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="asphalt_routes")
    origin = models.ForeignKey(AsphaltOrigin, on_delete=models.CASCADE, related_name="routes")
    km_ln = models.DecimalField(**KM)
    km_rp = models.DecimalField(**KM)
    km_pv = models.DecimalField(**KM)
    km_fo = models.DecimalField(**KM)

    class Meta:
        db_table = "asphalt_origin_routes"
        constraints = [
            models.UniqueConstraint(fields=["budget", "origin"], name="unique_asphalt_route"),
        ]

    def km(self) -> dict:
        return {"LN": self.km_ln, "RP": self.km_rp, "PV": self.km_pv, "FO": self.km_fo}

    def __str__(self):
        return f"{self.budget_id}: {self.origin}"
