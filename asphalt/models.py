"""Materiais asfálticos (UC-11).

As refinarias e distribuidoras são cadastradas no pricebook-engine (app
anp, /origens-asfalticas/), junto dos preços da ANP e do ICMS por UF.

- AsphaltBudgetConfig: por orçamento, o BDI dos materiais asfálticos, a
  série do reajuste, o destino e as coordenadas da obra com o fator de
  sinuosidade (sugestão dos km pelas coordenadas das origens).
- AsphaltOriginRoute: por orçamento e origem (id do pricebook-engine), os
  km por tipo de via até a obra.

As origens, os preços (ANP), o ICMS por UF e os custos de transporte não
são gravados aqui: saem do pricebook-engine e do composition-engine a cada
consulta.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from app.models import Budget

KM = {"max_digits": 12, "decimal_places": 3, "default": 0, "validators": [MinValueValidator(0)]}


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
    # Coordenadas da obra (graus, SIRGAS 2000/WGS 84) e o fator de
    # sinuosidade: km sugerido = distância em linha reta × fator.
    destination_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    destination_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    route_factor = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=Decimal("1.30"),
        validators=[MinValueValidator(Decimal("1.00")), MaxValueValidator(Decimal("3.00"))],
    )
    # Associação SICRO → produto ANP escolhida pelo usuário neste orçamento.
    material_products = models.JSONField(default=dict, blank=True)
    # Composição de transporte do SICRO (R$/t·km) dos materiais asfálticos
    # por tipo de via, escolhida no orçamento (caminhão tanque, por exemplo).
    # Vale no lugar do transporte que o SICRO usa para o material; sem ela,
    # vale o do SICRO, e o SICRO em geral não transporta asfalto nas
    # composições.
    transport_ln = models.CharField(max_length=20, blank=True, default="")
    transport_rp = models.CharField(max_length=20, blank=True, default="")
    transport_pv = models.CharField(max_length=20, blank=True, default="")
    transport_fo = models.CharField(max_length=20, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "asphalt_budget_configs"

    def transports(self) -> dict[str, str]:
        """Código escolhido por via (só as preenchidas)."""
        codes = {"LN": self.transport_ln, "RP": self.transport_rp, "PV": self.transport_pv, "FO": self.transport_fo}
        return {via: code for via, code in codes.items() if code}

    def __str__(self):
        return f"Orçamento {self.budget_id}"


class AsphaltOriginRoute(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="asphalt_routes")
    # Id da origem no pricebook-engine (AsphaltOrigin do app anp).
    origin_id = models.PositiveIntegerField()
    km_ln = models.DecimalField(**KM)
    km_rp = models.DecimalField(**KM)
    km_pv = models.DecimalField(**KM)
    km_fo = models.DecimalField(**KM)

    class Meta:
        db_table = "asphalt_origin_routes"
        constraints = [
            models.UniqueConstraint(fields=["budget", "origin_id"], name="unique_asphalt_route"),
        ]

    def km(self) -> dict:
        return {"LN": self.km_ln, "RP": self.km_rp, "PV": self.km_pv, "FO": self.km_fo}

    def __str__(self):
        return f"{self.budget_id}: origem {self.origin_id}"


class AsphaltComposition(models.Model):
    """Composições próprias criadas na tela dos materiais asfálticos.

    Por orçamento e material escolhido, duas composições principais
    independentes, cada uma no serviço, com o fator e o BDI que o usuário
    escolher:

    - acquisition: "Aquisição de <material>" (unidade do material), o
      material do SICRO (1 unidade), que vale o preço da substituição
      (ANP + ICMS) quando houver;
    - transport: "Transporte de <material>" (t), as composições de
      transporte do SICRO por via × km da origem adotada.

    combined guarda a antiga principal "Fornecimento e transporte de
    <material>" (material + transporte) de registros anteriores; não é
    mais criada. Criar de novo atualiza a composição (nome, origem e km)."""

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="asphalt_compositions")
    material_code = models.CharField(max_length=20)
    acquisition = models.ForeignKey(
        "own_items.OwnItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    transport = models.ForeignKey(
        "own_items.OwnItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    combined = models.ForeignKey(
        "own_items.OwnItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Origem (id do pricebook-engine) e nome dela quando o transporte foi montado.
    origin_id = models.PositiveIntegerField(null=True, blank=True)
    origin_name = models.CharField(max_length=200, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "asphalt_compositions"
        constraints = [
            models.UniqueConstraint(fields=["budget", "material_code"], name="unique_asphalt_composition"),
        ]

    def __str__(self):
        return f"{self.budget_id}: {self.material_code}"
