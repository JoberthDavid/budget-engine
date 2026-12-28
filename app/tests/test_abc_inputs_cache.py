"""Cache dos insumos valorizados da curva ABC de insumos."""

from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from app.adapters.composition_inputs_cache import from_payload, to_payload
from app.models import Budget, BudgetComposition, CompositionInputsCache
from app.tests.test_abc_inputs_api import VALUED, ABCInputsFixture


class ABCInputsCacheTests(ABCInputsFixture):

    def called(self):
        codes = sorted(f"{call[0]}@{call[1]}" for call in self.inputs.calls)
        self.inputs.calls.clear()
        return codes

    def test_segunda_consulta_vem_do_cache(self):
        first = self.get().json()
        self.assertEqual(first["cache"], {"hits": 0, "misses": 2, "refreshed": False})
        self.assertEqual(len(self.called()), 2)
        self.assertEqual(CompositionInputsCache.objects.count(), 2)

        second = self.get().json()
        self.assertEqual(second["cache"], {"hits": 2, "misses": 0, "refreshed": False})
        self.assertEqual(self.called(), [])
        self.assertEqual(second["curve"], first["curve"])

    def test_valorizacao_de_versao_anterior_e_recalculada(self):
        # Antes da versão 2, os arredondamentos do SICRO não iam para os insumos.
        self.get()
        self.called()
        for row in CompositionInputsCache.objects.all():
            row.payload.pop("version")
            row.save()

        body = self.get().json()
        self.assertEqual(body["cache"], {"hits": 0, "misses": 2, "refreshed": False})
        self.assertEqual(len(self.called()), 2)
        self.assertTrue(all(row.payload["version"] == 2 for row in CompositionInputsCache.objects.all()))

    def test_mudar_quantidade_nao_recalcula_composicoes(self):
        self.get()
        self.called()

        self.s1.quantity = Decimal("200")
        self.s1.save()
        body = self.get().json()

        self.assertEqual(self.called(), [])
        self.assertEqual(body["cache"]["hits"], 2)
        # M2 só está na 0307731: 200 × 0,5 × 45 = 4500.
        materials = next(g for g in body["curve"]["groups"] if g["group"] == "MA")
        self.assertEqual(materials["items"][0]["code"], "M2")
        self.assertEqual(materials["items"][0]["total_cost"], "4500.00")

    def test_composicao_nova_e_a_unica_calculada(self):
        self.get()
        self.called()

        composition = self.add(self.s1, "1416201", "1")
        composition.reference_base_date = "2023-01-01"
        composition.save()
        body = self.get().json()

        self.assertEqual(self.called(), ["1416201@2023-01-01"])
        self.assertEqual(body["cache"], {"hits": 2, "misses": 1, "refreshed": False})

    def test_contexto_diferente_nao_usa_o_cache(self):
        self.get()
        self.called()

        Budget.objects.filter(pk=self.budget.pk).update(source_file_uf="go")
        body = self.get().json()

        self.assertEqual(body["cache"]["misses"], 2)
        self.assertEqual(self.inputs.calls[0][2]["source_file_uf"], "GO")
        self.assertEqual(CompositionInputsCache.objects.count(), 4)

    def test_outro_orcamento_aproveita_o_cache(self):
        self.get()
        self.called()

        other = Budget.objects.create(
            project=self.budget.project, source_file_uf="DF", methodology="SC",
            type_system="ON", monetary_base_date="2023-07-01",
        )
        service = other.services.create(code="X", description="X", unit="m", quantity=Decimal("3"))
        BudgetComposition.objects.create(
            budget=other, service=service, composition_id="0307731",
            reference_base_date="2023-07-01", factor=Decimal("1"),
        )
        body = self.client.get(f"/budgets/{other.pk}/abc/inputs").json()

        self.assertEqual(self.called(), [])
        self.assertEqual(body["cache"], {"hits": 1, "misses": 0, "refreshed": False})

    def test_refresh_recalcula_e_regrava(self):
        self.get()
        self.called()
        old = timezone.now() - timedelta(days=3)
        CompositionInputsCache.objects.update(calculated_at=old)

        body = self.get(refresh="true").json()

        self.assertEqual(body["cache"], {"hits": 0, "misses": 2, "refreshed": True})
        self.assertEqual(len(self.called()), 2)
        self.assertEqual(CompositionInputsCache.objects.count(), 2)
        self.assertFalse(CompositionInputsCache.objects.filter(calculated_at=old).exists())

    def test_erro_nao_vai_para_o_cache(self):
        self.add(self.s1, "9999999", "1")
        self.get()
        self.called()

        body = self.get().json()

        self.assertEqual(self.called(), ["9999999@2023-07-01"])
        self.assertEqual(body["cache"], {"hits": 2, "misses": 1, "refreshed": False})
        self.assertFalse(CompositionInputsCache.objects.filter(composition_id="9999999").exists())

    @override_settings(ABC_INPUTS_CACHE_TTL_DAYS=30)
    def test_cache_vencido_e_recalculado(self):
        self.get()
        self.called()
        CompositionInputsCache.objects.update(calculated_at=timezone.now() - timedelta(days=31))

        body = self.get().json()

        self.assertEqual(body["cache"]["misses"], 2)
        self.assertEqual(CompositionInputsCache.objects.count(), 2)

    @override_settings(ABC_INPUTS_CACHE_TTL_DAYS=0)
    def test_prazo_zero_desliga_o_cache(self):
        self.get()
        body = self.get().json()

        self.assertEqual(body["cache"]["hits"], 0)
        self.assertEqual(len(self.called()), 4)
        self.assertEqual(CompositionInputsCache.objects.count(), 0)

    def test_comando_limpa_o_cache_com_filtros(self):
        self.get()
        Budget.objects.filter(pk=self.budget.pk).update(source_file_uf="go")
        self.get()
        self.assertEqual(CompositionInputsCache.objects.count(), 4)

        out = StringIO()
        call_command("limpar_cache_insumos", "--uf", "go", "--composicao", "0307731", stdout=out)
        self.assertIn("1 composição", out.getvalue())
        self.assertEqual(CompositionInputsCache.objects.count(), 3)

        call_command("limpar_cache_insumos", "--data-base", "2023-07-01", stdout=StringIO())
        self.assertEqual(CompositionInputsCache.objects.count(), 0)

    def test_payload_preserva_decimais_e_nulos(self):
        for composition in VALUED.values():
            self.assertEqual(from_payload(to_payload(composition)), composition)
