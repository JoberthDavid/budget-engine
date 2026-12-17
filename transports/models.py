"""Transportes do orçamento (UC-10).

O composition-engine devolve, para cada composição, o fator de cada item
transportado × transporte (t por unidade da composição). O usuário informa,
por serviço e item transportado, a origem, o destino e a distância por tipo
de via. Daí saem o momento de transporte (t·km), a distância média de
transporte (DMT) de cada material e, conforme o modo do orçamento:

- EMBEDDED: o custo do transporte entra no custo unitário das composições,
  como no SICRO;
- SERVICES: as composições ficam sem transporte e o orçamento recebe os
  serviços de transporte, com quantidade = momento (t·km).
"""

from django.db import models

from app.models import Budget, BudgetService

KM = {"max_digits": 12, "decimal_places": 3, "default": 0}


class BudgetTransportConfig(models.Model):
    class Mode(models.TextChoices):
        EMBEDDED = "EMBEDDED", "Transporte nas composições"
        SERVICES = "SERVICES", "Serviços de transporte no orçamento"

    budget = models.OneToOneField(
        Budget,
        on_delete=models.CASCADE,
        related_name="transport_config",
    )
    mode = models.CharField(
        max_length=10,
        choices=Mode.choices,
        default=Mode.EMBEDDED,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "budget_transport_configs"

    def __str__(self):
        return f"{self.budget_id}: {self.mode}"


class ServiceTransportRoute(models.Model):
    """Origem, destino e distâncias de um item transportado em um serviço."""

    service = models.ForeignKey(
        BudgetService,
        on_delete=models.CASCADE,
        related_name="transport_routes",
    )
    # Material (M...) ou produto de atividade auxiliar transportado.
    item_code = models.CharField(max_length=100)

    origin = models.CharField(max_length=200, blank=True, default="")
    # Local de fornecimento de onde o material sai (UC15). O texto de
    # origin continua gravado: é o que aparece no relatório e sobrevive à
    # desativação do local.
    supplier_location = models.ForeignKey(
        "occurrences.SupplierLocation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transport_routes",
    )
    destination = models.CharField(max_length=200, blank=True, default="")

    # Distância por tipo de via (km): leito natural, revestimento
    # primário, pavimentada e ferrovia.
    km_ln = models.DecimalField(**KM)
    km_rp = models.DecimalField(**KM)
    km_pv = models.DecimalField(**KM)
    km_fo = models.DecimalField(**KM)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "service_transport_routes"
        ordering = ["service_id", "item_code"]
        constraints = [
            models.UniqueConstraint(
                fields=["service", "item_code"],
                name="unique_service_transport_item",
            ),
        ]

    def km(self, via: str):
        return getattr(self, f"km_{via.lower()}")

    def __str__(self):
        return f"{self.service_id} {self.item_code}"


class CompositionTransportsCache(models.Model):
    """Fatores de transporte de uma composição (só dependem da estrutura).

    A chave é a composição e a data-base de referência (o analítico); a
    mesma linha serve a todos os orçamentos e UFs.
    """

    composition_id = models.CharField(max_length=100)
    reference_base_date = models.DateField()
    payload = models.JSONField()
    calculated_at = models.DateTimeField()

    class Meta:
        db_table = "composition_transports_cache"
        constraints = [
            models.UniqueConstraint(
                fields=["composition_id", "reference_base_date"],
                name="unique_composition_transports_context",
            ),
        ]

    def __str__(self):
        return f"{self.composition_id} {self.reference_base_date:%m/%Y}"
