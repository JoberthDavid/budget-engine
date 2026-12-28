from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import CompositionInputsCache, Budget, BudgetComposition, BudgetService, Project
from app.ports.composition_calculator import (
    CompositionNotFoundError,
    ValuedComposition,
    ValuedInput,
)


def material(code, quantity, price, description=None):
    quantity, price = Decimal(quantity), Decimal(price)
    return ValuedInput(
        group="MA", code=code, description=description or f"Material {code}", unit="kg",
        quantity=quantity, unit_price=price, productive_quantity=None,
        unproductive_quantity=None, productive_price=None, unproductive_price=None,
        total_cost=quantity * price,
    )


def labor(code, hours, price):
    hours, price = Decimal(hours), Decimal(price)
    return ValuedInput(
        group="MO", code=code, description=f"Profissional {code}", unit="h",
        quantity=hours, unit_price=price, productive_quantity=None,
        unproductive_quantity=None, productive_price=None, unproductive_price=None,
        total_cost=hours * price,
    )


def equipment(code, productive, unproductive, chp, chi):
    productive, unproductive = Decimal(productive), Decimal(unproductive)
    chp, chi = Decimal(chp), Decimal(chi)
    return ValuedInput(
        group="EQ", code=code, description=f"Equipamento {code}", unit="h",
        quantity=productive + unproductive, unit_price=None,
        productive_quantity=productive, unproductive_quantity=unproductive,
        productive_price=chp, unproductive_price=chi,
        total_cost=productive * chp + unproductive * chi,
    )


# Por unidade da composição.
VALUED = {
    # 6,00 + 2,50 + 1,40 = 9,90 em insumos; FIC 0,10; custo 10,00.
    "1416201": ValuedComposition(
        composition_id="1416201", reference_base_date="2023-07-01",
        unit_cost=Decimal("10.00"), inputs_cost=Decimal("9.90"),
        fic_cost=Decimal("0.10"), unallocated_cost=Decimal("0.10"),
        inputs=(
            material("M1", "2", "3"),
            equipment("E1", "0.5", "0.25", "4", "2"),
            labor("P1", "1", "1.40"),
        ),
    ),
    # 30,00 + 45,00 + 3,50 = 78,50 em insumos; FIC 1,50; custo 80,00.
    "0307731": ValuedComposition(
        composition_id="0307731", reference_base_date="2023-07-01",
        unit_cost=Decimal("80.00"), inputs_cost=Decimal("78.50"),
        fic_cost=Decimal("1.50"), unallocated_cost=Decimal("1.50"),
        inputs=(
            material("M1", "10", "3"),
            material("M2", "1", "45"),
            labor("P1", "2.5", "1.40"),
        ),
    ),
}


class FakeInputs:
    def __init__(self):
        self.calls = []

    def value_inputs(self, *, composition_id, reference_base_date, **context):
        self.calls.append((composition_id, reference_base_date, context))
        if composition_id not in VALUED:
            raise CompositionNotFoundError(f"Composição não encontrada: {composition_id}")
        return VALUED[composition_id]


class ABCInputsFixture(TestCase):
    """Orçamento com duas composições e o composition-engine falso."""

    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="df", methodology="SC",
            type_system="ON", monetary_base_date="2023-07-01",
        )
        self.s1 = BudgetService.objects.create(
            budget=self.budget, code="S1", description="Serviço 1", unit="m", quantity=Decimal("100")
        )
        s2 = BudgetService.objects.create(
            budget=self.budget, code="S2", description="Serviço 2", unit="m", quantity=Decimal("2")
        )
        # 1416201: 100 × 1 + 2 × 10 = 120 unidades; 0307731: 100 × 0,5 = 50.
        self.add(self.s1, "1416201", "1")
        self.add(self.s1, "0307731", "0.5")
        self.add(s2, "1416201", "10")
        self.inputs = FakeInputs()
        patcher = patch("app.api.abc_views.get_composition_inputs", return_value=self.inputs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def add(self, service, code, factor):
        return BudgetComposition.objects.create(
            budget=self.budget, service=service, composition_id=code,
            reference_base_date="2023-07-01", factor=Decimal(factor),
        )

    def get(self, **params):
        return self.client.get(f"/budgets/{self.budget.pk}/abc/inputs", params)

    def group(self, body, name):
        return next(g for g in body["curve"]["groups"] if g["group"] == name)


class BudgetABCInputsAPITests(ABCInputsFixture):
    def test_soma_os_insumos_pela_quantidade_da_composicao_no_orcamento(self):
        response = self.get()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()

        materials = self.group(body, "MA")
        self.assertEqual(materials["total_cost"], "4470.00")
        m2, m1 = materials["items"]
        self.assertEqual((m2["code"], m2["total_cost"], m2["quantity"]), ("M2", "2250.00", "50.000000"))
        # M1: 2 × 120 + 10 × 50 = 740 kg a R$ 3,00.
        self.assertEqual((m1["code"], m1["total_cost"], m1["quantity"]), ("M1", "2220.00", "740.000000"))
        self.assertEqual(m1["unit_price"], "3")
        self.assertEqual(m1["composition_codes"], ["1416201", "0307731"])
        self.assertEqual(m2["participation"], "50.3356")
        self.assertEqual(m1["accumulated_participation"], "100.0000")

        equipment_item = self.group(body, "EQ")["items"][0]
        self.assertEqual(equipment_item["total_cost"], "300.00")
        self.assertEqual(equipment_item["productive_quantity"], "60.000000")
        self.assertEqual(equipment_item["unproductive_quantity"], "30.000000")
        self.assertIsNone(equipment_item["unit_price"])

        self.assertEqual(self.group(body, "MO")["items"][0]["total_cost"], "343.00")

    def test_concilia_insumos_e_fic_com_o_custo_direto(self):
        curve = self.get().json()["curve"]
        self.assertEqual(curve["compositions_cost"], "5200.00")
        self.assertEqual(curve["inputs_cost"], "5113.00")
        self.assertEqual(curve["fic_cost"], "87.00")
        self.assertEqual(curve["rounding"], "0.00")
        self.assertEqual(curve["group_totals"], {"MA": "4470.00", "MO": "343.00", "EQ": "300.00"})

    def test_diferenca_vem_detalhada_por_composicao(self):
        from dataclasses import replace
        from unittest.mock import patch

        self.assertEqual(self.get().json()["curve"]["rounding_by_composition"], [])
        # 1,00 por unidade da 0307731 sem insumo nem FIC.
        changed = replace(VALUED["0307731"], unit_cost=Decimal("81.00"))
        CompositionInputsCache.objects.all().delete()
        with patch.dict(VALUED, {"0307731": changed}):
            curve = self.get().json()["curve"]
        diff = Decimal(curve["rounding"])
        self.assertGreater(diff, 0)
        self.assertEqual(curve["rounding_by_composition"], [{"composition_id": "0307731", "value": str(diff)}])

    def test_cada_composicao_e_valorizada_uma_vez_com_o_contexto_do_orcamento(self):
        self.get()
        self.assertEqual(sorted(call[0] for call in self.inputs.calls), ["0307731", "1416201"])
        context = self.inputs.calls[0][2]
        self.assertEqual(context["source_file_uf"], "DF")
        self.assertEqual(context["monetary_base_date"], "2023-07-01")

    def test_filtra_um_grupo(self):
        groups = self.get(group="eq").json()["curve"]["groups"]
        self.assertEqual([g["group"] for g in groups], ["EQ"])

    def test_limites_mudam_a_classe(self):
        materials = self.group(self.get(a_limit="50").json(), "MA")
        self.assertEqual([i["classification"] for i in materials["items"]], ["A", "B"])
        self.assertEqual(materials["classes"][1], {
            "classification": "B", "count": 1, "total_cost": "2220.00", "participation": "49.6644",
        })

    def test_grupo_invalido_responde_400(self):
        self.assertEqual(self.get(group="XX").status_code, 400)

    def test_composicao_que_nao_se_calcula_deixa_a_curva_nula(self):
        self.add(self.s1, "9999999", "1")
        body = self.get().json()
        self.assertIsNone(body["curve"])
        self.assertEqual(body["issues"][0]["code"], "COMPOSITION_CALCULATION_ERROR")
        self.assertIn("9999999", body["issues"][0]["message"])

    def test_orcamento_sem_composicoes_tem_curvas_vazias(self):
        BudgetComposition.objects.all().delete()
        curve = self.get().json()["curve"]
        self.assertEqual(curve["inputs_cost"], "0.00")
        self.assertEqual([g["items"] for g in curve["groups"]], [[], [], []])

    def test_exige_escopo_de_leitura(self):
        self.authenticate("budgets:projects:read")
        self.assertEqual(self.get().status_code, 403)
