"""Composições próprias (UC-19, passo 2): estrutura, ciclo, uso e cálculo."""

from datetime import date
from decimal import Decimal

from app.api.abc_views import budget_calculation_request
from app.models import BudgetComposition, BudgetService
from input_values.models import BudgetCompositionStructure, BudgetCompositionStructureItem
from own_items.compositions import budget_compositions, cycle_path, domain_compositions
from own_items.models import OwnCompositionItem, OwnItem, OwnItemPrice
from own_items.pricing import budget_engine_values
from own_items.tests.test_own_items import OwnItemApiBase


class OwnCompositionBase(OwnItemApiBase):
    def setUp(self):
        super().setUp()
        self.material = self.own("MA", "PM-0001", "m³")
        self.equipment = self.own("EQ", "PE-0001", "h")
        self.root = self.own("CO", "PC-0001", "m²", production=Decimal("10"))
        self.aux = self.own("CO", "PC-0002", "m³", production=Decimal("5"))

    def own(self, kind, code, unit, production=None):
        return OwnItem.objects.create(
            kind=kind, code=code, description=f"Item {code}", unit=unit, owner_user_id=1, production=production
        )

    def put(self, item, items, production="10", client=None):
        return (client or self.user).put(
            f"/own-items/{item.pk}/structure",
            {"production": production, "fic": "0.01", "composition_group": "CP", "items": items},
            format="json",
        )


class OwnCompositionTests(OwnCompositionBase):
    def test_grava_e_le_a_estrutura(self):
        created = self.user.post(
            "/own-items", {"kind": "CO", "description": "Calçada", "unit": "m²"}, format="json"
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["code"], "PC-0003")
        response = self.put(self.root, [
            {"input_group": "EQ", "code": "pe-0001", "quantity": "1", "input_use": "0.8"},
            {"input_group": "MO", "code": "P9824", "description": "Servente", "unit": "h", "quantity": "2"},
            {"input_group": "MA", "code": "PM-0001", "description": "ignorada", "quantity": "0.1"},
            {"input_group": "AX", "code": "PC-0002", "quantity": "0.5"},
        ])
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual((data["production"], data["fic"], data["composition_group"]), ("10.0000000", "0.0100000", "CP"))
        self.assertEqual(
            [(row["code"], row["own"], row["description"], row["unit"]) for row in data["items"]],
            [
                ("PE-0001", True, "Item PE-0001", "h"),
                ("P9824", False, "Servente", "h"),
                ("PM-0001", True, "Item PM-0001", "m³"),
                ("PC-0002", True, "Item PC-0002", "m³"),
            ],
        )
        self.assertEqual(self.user.get(f"/own-items/{self.root.pk}/structure").json()["items"][0]["input_use"], "0.800000")
        # Usado na composição: não exclui nem troca de código.
        self.assertEqual(self.user.delete(f"/own-items/{self.material.pk}").status_code, 409)
        self.assertTrue(self.user.get(f"/own-items/{self.aux.pk}").json()["in_use"])

    def test_recusa_grupo_errado_ciclo_e_producao_zero(self):
        wrong = self.put(self.root, [{"input_group": "MA", "code": "PE-0001", "quantity": "1"}])
        self.assertEqual(wrong.status_code, 400)
        self.assertIn("equipamento", wrong.json()["items"][0])
        composition_as_input = self.put(self.root, [{"input_group": "MA", "code": "PC-0002", "quantity": "1"}])
        self.assertEqual(composition_as_input.status_code, 400)
        itself = self.put(self.root, [{"input_group": "AX", "code": "PC-0001", "quantity": "1"}])
        self.assertEqual(itself.status_code, 400)
        self.assertEqual(self.put(self.root, [{"input_group": "AX", "code": "PC-0002", "quantity": "1"}]).status_code, 200)
        cycle = self.put(self.aux, [{"input_group": "AX", "code": "PC-0001", "quantity": "1"}], production="5")
        self.assertEqual(cycle.status_code, 400)
        self.assertEqual(cycle.json()["items"], ["Ciclo de auxiliares: PC-0002 → PC-0001 → PC-0002."])
        zero = self.put(self.root, [], production="0")
        self.assertEqual(zero.status_code, 400)
        no_use = self.put(self.root, [{"input_group": "EQ", "code": "PE-0001", "quantity": "1"}])
        self.assertEqual(no_use.status_code, 400)

    def test_so_composicao_tem_estrutura_e_so_quem_ve(self):
        self.assertEqual(self.user.get(f"/own-items/{self.material.pk}/structure").status_code, 404)
        self.assertEqual(self.outsider.get(f"/own-items/{self.root.pk}/structure").status_code, 404)
        self.assertEqual(self.put(self.root, [], client=self.outsider).status_code, 404)

    def test_composicao_nao_tem_preco_no_projeto(self):
        listed = self.user.get(f"/projects/{self.personal.pk}/own-item-prices").json()["items"]
        self.assertNotIn("PC-0001", [item["code"] for item in listed])
        response = self.user.put(
            f"/projects/{self.personal.pk}/own-item-prices/{self.root.pk}",
            {"price_date": "2023-07-01", "value": "1"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)

    def test_ciclo_indireto(self):
        OwnCompositionItem.objects.create(composition=self.aux, input_group="AX", code="PC-0001", quantity=1)
        compositions = domain_compositions(self.personal)
        self.assertEqual(cycle_path("PC-0001", ["PC-0002"], compositions), ["PC-0001", "PC-0002", "PC-0001"])
        self.assertIsNone(cycle_path("PC-0001", ["0307731"], compositions))


class OwnCompositionCalculationTests(OwnCompositionBase):
    def setUp(self):
        super().setUp()
        OwnCompositionItem.objects.create(composition=self.root, input_group="EQ", code="PE-0001", quantity=1, input_use=Decimal("0.5"))
        OwnCompositionItem.objects.create(composition=self.root, input_group="AX", code="PC-0002", quantity=Decimal("0.2"))
        OwnCompositionItem.objects.create(composition=self.aux, input_group="MA", code="PM-0001", quantity=2)
        # Composição de outro domínio e composição própria não usada ficam de fora.
        OwnItem.objects.create(kind="CO", code="PC-0001", description="x", unit="m", owner_user_id=2, production=1)
        self.own("CO", "PC-0009", "m", production=Decimal("1"))
        service = BudgetService.objects.create(
            budget=self.budget, label=1, code="S1", description="S", unit="m²", quantity=Decimal("3"),
        )
        BudgetComposition.objects.create(
            budget=self.budget, service=service, label=1, composition_id="PC-0001",
            reference_base_date="2023-07-01", factor=Decimal("1"),
        )

    def test_vai_ao_calculo_em_qualquer_data_base(self):
        self.assertEqual([item.code for item in budget_compositions(self.budget)], ["PC-0001", "PC-0002"])
        request = budget_calculation_request(self.budget)
        payloads = request.structures_for("2023-07-01")
        self.assertEqual([payload["generic_item"] for payload in payloads], ["PC-0001", "PC-0002"])
        self.assertEqual(request.structures_for("2017-01-01"), payloads)
        root = payloads[0]
        self.assertEqual((root["production"], root["unit"]), ("10.0000000", "m²"))
        self.assertEqual(
            [(row["generic_item"], row["input_use"]) for row in root["equipments"]], [("PE-0001", "0.500000")]
        )
        self.assertEqual([row["generic_item"] for row in root["activities"]], ["PC-0002"])

    def test_auxiliar_propria_dentro_da_estrutura_do_orcamento(self):
        BudgetComposition.objects.all().delete()
        structure = BudgetCompositionStructure.objects.create(
            budget=self.budget, code="0307731", reference_base_date="2023-07-01", production=1
        )
        BudgetCompositionStructureItem.objects.create(structure=structure, input_group="AX", code="PC-0002", quantity=1)
        self.assertEqual([item.code for item in budget_compositions(self.budget)], ["PC-0002"])

    def test_avisos_dos_insumos_das_composicoes(self):
        OwnItemPrice.objects.create(
            project=self.personal, item=self.equipment, price_date=date(2023, 7, 1),
            productive_value=Decimal("100"), unproductive_value=Decimal("40"),
        )
        messages = [message for _, message in budget_engine_values(self.budget).issues]
        self.assertEqual(messages, ["PM-0001: item próprio sem preço no projeto."])
        self.aux.production = None
        self.aux.save()
        messages = [message for _, message in budget_engine_values(self.budget).issues]
        self.assertIn("PC-0002: composição própria sem produção; complete a estrutura.", messages)
        self.assertEqual(
            [payload["generic_item"] for payload in budget_calculation_request(self.budget).structures_for("2023-07-01")],
            ["PC-0001"],
        )

    def test_dados_do_calculo_para_o_painel(self):
        data = self.user.get(f"/budgets/{self.budget.pk}/calculation-data").json()
        self.assertEqual(
            [payload["generic_item"] for payload in data["compositions_by_base_date"]["2023-07-01"]],
            ["PC-0001", "PC-0002"],
        )

    def test_estrutura_do_orcamento_recusa_proprio_no_grupo_errado(self):
        structure = BudgetCompositionStructure.objects.create(
            budget=self.budget, code="0307731", reference_base_date="2023-07-01", production=1
        )
        response = self.user.put(
            f"/composition-structures/{structure.pk}",
            {"items": [{"input_group": "MA", "code": "PC-0002", "quantity": "1"}]},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        ok = self.user.put(
            f"/composition-structures/{structure.pk}",
            {"items": [{"input_group": "AX", "code": "PC-0002", "quantity": "1"}]},
            format="json",
        )
        self.assertEqual(ok.status_code, 200, ok.content)

    def test_transportes_da_composicao_propria_ficam_de_fora_com_aviso(self):
        from transports.application import load_factors, stored_services

        class Port:
            calls = []

            def transport_factors(self, **kwargs):
                self.calls.append(kwargs["composition_id"])
                return []

        port = Port()
        factors, issues = load_factors(self.budget, stored_services(self.budget), port)
        self.assertEqual(port.calls, [])
        self.assertEqual(factors, {})
        self.assertEqual([(issue.code, issue.severity) for issue in issues], [("OWN_COMPOSITION_TRANSPORTS", "WARNING")])
