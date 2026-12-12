from decimal import Decimal

from django.test import TestCase

from app.adapters.bdi_provider import DjangoBDIProvider
from app.models import Budget, Project
from app.ports.bdi_provider import BDINotFoundError, BDIProviderError
from bdi.models import BDI, BDIMethod, BDIQuota, BudgetBDI


class DjangoBDIProviderTests(TestCase):
    def setUp(self):
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project,
            source_file_uf="DF",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2017-01-01",
        )
        self.other = Budget.objects.create(
            project=project,
            source_file_uf="DF",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2017-01-01",
        )
        self.bdi = BDI.objects.create(
            name="BDI padrão",
            slug="bdi-padrao",
            method=BDIMethod.objects.create(method="SICRO"),
        )
        for description, percentage in (("ADMINISTRAÇÃO CENTRAL", "3"), ("LUCRO", "8")):
            BDIQuota.objects.create(
                bdi=self.bdi,
                group="A",
                description=description,
                percentage=Decimal(percentage),
                variable="X",
                base="CD",
            )
        self.link = BudgetBDI.objects.create(budget=self.budget, bdi=self.bdi)

    def test_calcula_o_bdi_das_parcelas_atuais(self):
        factor = DjangoBDIProvider().factor(budget_id=str(self.budget.pk), budget_bdi_id=str(self.link.pk))

        self.assertEqual(factor.pv_over_cd, Decimal("1.110000"))
        self.assertEqual(factor.bdi_over_cd, Decimal("11.0000"))
        self.assertEqual(factor.name, "BDI padrão")

    def test_vinculo_de_outro_orcamento_nao_vale(self):
        with self.assertRaises(BDINotFoundError):
            DjangoBDIProvider().factor(budget_id=str(self.other.pk), budget_bdi_id=str(self.link.pk))

    def test_vinculo_inexistente(self):
        with self.assertRaises(BDINotFoundError):
            DjangoBDIProvider().factor(budget_id=None, budget_bdi_id="9999")

    def test_parcelas_impossiveis(self):
        BDIQuota.objects.create(
            bdi=self.bdi, group="B", description="RISCOS", percentage=Decimal("100"), variable="R", base="PV"
        )

        with self.assertRaises(BDIProviderError):
            DjangoBDIProvider().factor(budget_id=None, budget_bdi_id=str(self.link.pk))
