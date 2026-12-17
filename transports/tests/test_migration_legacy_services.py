"""Migration 0008: os serviços de transporte antigos saem do orçamento."""

import importlib
from decimal import Decimal

from django.apps import apps
from django.test import TestCase

from app.models import Budget, BudgetComposition, BudgetService, Project

migration = importlib.import_module("app.migrations.0008_remove_servicos_de_transporte_antigos")


class RemoveLegacyTransportServicesTests(TestCase):
    def test_apaga_so_os_servicos_de_transporte_gerados(self):
        project = Project.objects.create(code="PRJ", name="Projeto")
        budget = Budget.objects.create(
            project=project, source_file_uf="df", methodology="SC", type_system="ON",
            monetary_base_date="2023-07-01",
        )
        user = BudgetService.objects.create(
            budget=budget, code="001", description="Tapa buraco", unit="m³", quantity=Decimal("1")
        )
        main = BudgetComposition.objects.create(
            budget=budget, service=user, composition_id="4915757", reference_base_date="2017-01-01",
            factor=Decimal("1"),
        )
        BudgetComposition.objects.create(
            budget=budget, service=user, composition_id="5914344", reference_base_date="2017-01-01",
            factor=Decimal("45"), transport_parent=main,
        )
        legacy = BudgetService.objects.create(
            budget=budget, code="5914344", description="Transporte", unit="tkm",
            quantity=Decimal("915000"), generated_transport_code="5914344",
        )
        BudgetComposition.objects.create(
            budget=budget, service=legacy, composition_id="5914344", reference_base_date="2017-01-01",
            factor=Decimal("1"),
        )

        migration.remove_generated_transport_services(apps, None)

        self.assertEqual(list(BudgetService.objects.values_list("code", flat=True)), ["001"])
        self.assertEqual(
            sorted(BudgetComposition.objects.values_list("composition_id", flat=True)), ["4915757", "5914344"]
        )
