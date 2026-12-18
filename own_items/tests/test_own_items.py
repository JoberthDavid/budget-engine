"""Itens próprios (UC-19): cadastro por domínio, código, preço por projeto
e valores enviados ao cálculo."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from app.domain.models import InputValueInput
from app.models import Budget, Project
from input_values.models import BudgetCompositionStructure, BudgetCompositionStructureItem, BudgetInputValue
from own_items.domain import code_problem, next_code
from own_items.models import OwnItem, OwnItemPrice
from own_items.pricing import budget_engine_values
from quotations.domain.sicro import PricebookError
from quotations.test_api import FakeIndexes

SCOPES = ["budgets:budgets:read", "budgets:budgets:update"]


def client_for(user_id, teams=()):
    client = APIClient()
    client.force_authenticate(
        user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username=f"user:{user_id}"),
        token={"sub": f"user:{user_id}", "scope": SCOPES, "teams": list(teams), "superuser": False},
    )
    return client


class FakeChecker:
    def __init__(self, existing=(), error=None):
        self.existing = set(existing)
        self.error = error

    def exists(self, code):
        if self.error:
            raise PricebookError(self.error)
        return code in self.existing


class DomainRulesTests(TestCase):
    def test_codigo_no_padrao_do_sicro_e_recusado(self):
        for code in ("0307731", "E9155", "A1234", "P9824", "M0028"):
            self.assertIsNotNone(code_problem(code), code)
        for code in ("PM-0001", "PE-0001", "CANT-01", "M00280"):
            self.assertIsNone(code_problem(code), code)
        self.assertIsNotNone(code_problem("-X"))
        self.assertIsNotNone(code_problem("A" * 21))

    def test_proximo_codigo(self):
        self.assertEqual(next_code("MA", []), "PM-0001")
        self.assertEqual(next_code("MA", ["PM-0001", "PM-0007", "PE-0099", "XPTO"]), "PM-0008")
        self.assertEqual(next_code("EQ", ["PM-0001"]), "PE-0001")
        self.assertEqual(next_code("MO", []), "PO-0001")


class OwnItemApiBase(TestCase):
    def setUp(self):
        self.checker = FakeChecker(existing={"SICRO-1"})
        patcher = patch("own_items.api.views.get_code_checker", side_effect=lambda: self.checker)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.indexes = FakeIndexes()
        patcher = patch("own_items.pricing.get_index_port", return_value=self.indexes)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.user = client_for(1, teams=[10])
        self.mate = client_for(2, teams=[10])
        self.outsider = client_for(3)
        self.personal = Project.objects.create(code="P1", name="Pessoal", owner_user_id=1)
        self.team_project = Project.objects.create(code="P2", name="Da equipe", owner_user_id=2, team_id=10)
        self.budget = Budget.objects.create(
            project=self.personal, source_file_uf="DF", methodology="SC", type_system="ON",
            monetary_base_date="2023-07-01",
        )
        self.budget.refresh_from_db()

    def create(self, client=None, **body):
        data = {"kind": "MA", "description": "Brita reciclada", "unit": "m³", **body}
        return (client or self.user).post("/own-items", data, format="json")


class OwnItemApiTests(OwnItemApiBase):
    def test_cria_com_codigo_sugerido_por_tipo(self):
        first = self.create()
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual((first.json()["code"], first.json()["team_id"]), ("PM-0001", None))
        self.assertEqual(self.create().json()["code"], "PM-0002")
        self.assertEqual(self.create(kind="EQ", description="Rolo", unit="h").json()["code"], "PE-0001")
        nxt = self.user.get("/own-items/next-code", {"kind": "MA"}).json()
        self.assertEqual(nxt["code"], "PM-0003")
        # A equipe tem a sua sequência.
        self.assertEqual(self.user.get("/own-items/next-code", {"kind": "MA", "team_id": 10}).json()["code"], "PM-0001")

    def test_codigo_recusado(self):
        self.assertIn("padrão do SICRO", self.create(code="M0028").json()["code"][0])
        self.assertIn("já existe no SICRO", self.create(code="sicro-1").json()["code"][0])
        self.assertEqual(self.create(code="cant-01").json()["code"], "CANT-01")
        self.assertIn("Já existe", self.create(code="CANT-01").json()["code"][0])
        # Outro domínio pode repetir o código.
        self.assertEqual(self.create(self.outsider, code="CANT-01").status_code, 201)
        self.checker.error = "fora do ar"
        self.assertEqual(self.create(code="NOVO-1").status_code, 502)

    def test_massa_unitaria_so_para_material(self):
        item = self.create(kind="MO", description="Encarregado", unit="h", unit_mass="1.5").json()
        self.assertIsNone(item["unit_mass"])
        material = self.create(unit_mass="1.65").json()
        self.assertEqual(material["unit_mass"], "1.650000")

    def test_dominio_da_equipe(self):
        self.assertIn("não participa", self.create(self.outsider, team_id=10).json()["team_id"][0])
        item = self.create(team_id=10).json()
        self.assertEqual(item["team_id"], 10)
        self.assertEqual(self.mate.get(f"/own-items/{item['id']}").status_code, 200)
        self.assertEqual(self.outsider.get(f"/own-items/{item['id']}").status_code, 404)
        personal = self.create().json()
        self.assertEqual(self.mate.get(f"/own-items/{personal['id']}").status_code, 404)
        mine = [row["code"] for row in self.user.get("/own-items").json()["results"]]
        self.assertEqual(sorted(mine), ["PM-0001", "PM-0001"])
        theirs = [row["id"] for row in self.mate.get("/own-items").json()["results"]]
        self.assertEqual(theirs, [item["id"]])
        # Por projeto: só o domínio dele.
        listed = self.user.get("/own-items", {"project_id": self.team_project.pk}).json()["results"]
        self.assertEqual([row["id"] for row in listed], [item["id"]])
        self.assertEqual(self.outsider.get("/own-items", {"project_id": self.team_project.pk}).status_code, 404)

    def test_editar_inativar_e_excluir(self):
        item = self.create().json()
        url = f"/own-items/{item['id']}"
        changed = self.user.patch(url, {"code": "PM-0100", "description": "Brita 1 reciclada"}, format="json")
        self.assertEqual(changed.json()["code"], "PM-0100")
        self.user.put(
            f"/projects/{self.personal.pk}/own-item-prices/{item['id']}",
            {"price_date": "2023-07-01", "value": "50"}, format="json",
        )
        self.assertIn("não muda", self.user.patch(url, {"code": "PM-0200"}, format="json").json()["code"][0])
        self.assertEqual(self.user.delete(url).status_code, 409)
        self.assertFalse(self.user.patch(url, {"active": False}, format="json").json()["active"])
        unused = self.create().json()
        self.assertEqual(self.user.delete(f"/own-items/{unused['id']}").status_code, 204)


class ProjectPriceApiTests(OwnItemApiBase):
    def url(self, project, item_id=None):
        base = f"/projects/{project.pk}/own-item-prices"
        return f"{base}/{item_id}" if item_id else base

    def test_preco_por_projeto(self):
        material = self.create().json()
        equipment = self.create(kind="EQ", description="Rolo", unit="h").json()
        self.assertIn("Informe o preço", str(
            self.user.put(self.url(self.personal, material["id"]), {"price_date": "2024-05-01"}, format="json").json()
        ))
        saved = self.user.put(
            self.url(self.personal, material["id"]),
            {"price_date": "2024-05-10", "value": "110", "source": "Nota fiscal 123"}, format="json",
        )
        self.assertEqual(saved.status_code, 201, saved.content)
        self.assertEqual(saved.json()["price"]["value"], "110.0000")
        self.assertIn("produtivo", str(
            self.user.put(self.url(self.personal, equipment["id"]),
                          {"price_date": "2023-07-01", "productive_value": "200"}, format="json").json()
        ))
        self.user.put(
            self.url(self.personal, equipment["id"]),
            {"price_date": "2023-07-01", "productive_value": "200", "unproductive_value": "60", "value": "9"},
            format="json",
        )
        listed = self.user.get(self.url(self.personal)).json()["items"]
        prices = {row["code"]: row["price"] for row in listed}
        self.assertEqual(prices["PE-0001"]["productive_value"], "200.0000")
        self.assertIsNone(prices["PE-0001"]["value"])
        # Item pessoal não entra no projeto da equipe.
        self.assertEqual(self.user.put(
            self.url(self.team_project, material["id"]), {"price_date": "2024-05-10", "value": "1"}, format="json"
        ).status_code, 404)
        self.assertEqual(self.outsider.get(self.url(self.personal)).status_code, 404)
        self.assertEqual(self.user.delete(self.url(self.personal, material["id"])).status_code, 204)
        self.assertFalse(OwnItemPrice.objects.filter(item_id=material["id"]).exists())


class EngineValuesTests(OwnItemApiBase):
    def item(self, kind="MA", code="PM-0001", unit="m³"):
        return OwnItem.objects.create(kind=kind, code=code, description=code, unit=unit, owner_user_id=1)

    def test_preco_reajustado_e_equipamento_nas_duas_classificacoes(self):
        material = self.item()
        equipment = self.item("EQ", "PE-0001", "h")
        labor = self.item("MO", "PO-0001", "h")
        # Item de outro domínio não entra.
        OwnItem.objects.create(kind="MA", code="PM-0009", description="x", unit="t", owner_user_id=2)
        OwnItemPrice.objects.create(project=self.personal, item=material, price_date=date(2024, 5, 10), value=Decimal("110"))
        OwnItemPrice.objects.create(
            project=self.personal, item=equipment, price_date=date(2023, 7, 1),
            productive_value=Decimal("200"), unproductive_value=Decimal("60"),
        )
        OwnItemPrice.objects.create(project=self.personal, item=labor, price_date=date(2023, 7, 3), value=Decimal("30"))
        result = budget_engine_values(self.budget)
        values = {(item.code, item.classification): item for item in result.values}
        # IGP-DI: 1000 (07/2023) / 1100 (05/2024).
        self.assertEqual(values[("PM-0001", None)].value, Decimal("100.0000"))
        self.assertEqual(values[("PM-0001", None)].engine_data(), {
            "code": "PM-0001", "value": "100.0000", "classification": None, "own": True, "group": "MA", "unit": "m³",
        })
        self.assertEqual(values[("PE-0001", "PR")].value, Decimal("200.0000"))
        self.assertEqual(values[("PE-0001", "IM")].value, Decimal("60.0000"))
        self.assertEqual(values[("PO-0001", None)].group, "MO")
        self.assertNotIn(("PM-0009", None), values)
        self.assertEqual(result.issues, [])
        # Só um pedido de valores ao pricebook (o mesmo mês não reajusta).
        self.assertEqual(len(self.indexes.value_calls), 1)

    def test_valor_do_orcamento_vale_por_cima_e_sicro_continua(self):
        material = self.item()
        OwnItemPrice.objects.create(project=self.personal, item=material, price_date=date(2023, 7, 1), value=Decimal("50"))
        BudgetInputValue.objects.create(budget=self.budget, code="PM-0001", group="MA", value=Decimal("55"))
        BudgetInputValue.objects.create(budget=self.budget, code="M0028", group="MA", value=Decimal("95"))
        values = {item.code: item for item in budget_engine_values(self.budget).values}
        self.assertEqual((values["PM-0001"].value, values["PM-0001"].own), (Decimal("55"), True))
        self.assertEqual((values["M0028"].value, values["M0028"].own), (Decimal("95"), False))

    def test_avisos_sem_preco_e_sem_reajuste(self):
        material = self.item()
        self.item(code="PM-0002")
        structure = BudgetCompositionStructure.objects.create(
            budget=self.budget, code="0307731", reference_base_date="2023-07-01", production=1
        )
        BudgetCompositionStructureItem.objects.create(structure=structure, input_group="MA", code="PM-0002", quantity=1)
        OwnItemPrice.objects.create(project=self.personal, item=material, price_date=date(2010, 1, 1), value=Decimal("50"))
        result = budget_engine_values(self.budget)
        messages = [message for _, message in result.issues]
        self.assertIn("PM-0002: item próprio sem preço no projeto.", messages)
        self.assertTrue(any(message.startswith("PM-0001:") and "sem reajuste" in message for message in messages))
        self.assertEqual({item.code: item.value for item in result.values}["PM-0001"], Decimal("50.0000"))

    def test_dados_do_calculo_e_valor_de_insumo_do_orcamento(self):
        material = self.item()
        OwnItemPrice.objects.create(project=self.personal, item=material, price_date=date(2023, 7, 1), value=Decimal("50"))
        data = self.user.get(f"/budgets/{self.budget.pk}/calculation-data").json()
        self.assertEqual(data["input_values"], [
            {"code": "PM-0001", "value": "50.0000", "classification": None, "own": True, "group": "MA", "unit": "m³"}
        ])
        self.assertEqual(data["warnings"], [])
        # 13.1 aceita o código próprio com a descrição e a unidade do item.
        wrong = self.user.post(
            f"/budgets/{self.budget.pk}/input-values", {"code": "PM-0001", "group": "MO", "value": "1"}, format="json"
        )
        self.assertEqual(wrong.status_code, 400)
        created = self.user.post(
            f"/budgets/{self.budget.pk}/input-values", {"code": "pm-0001", "group": "MA", "value": "52"}, format="json"
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual((created.json()["description"], created.json()["unit"]), ("PM-0001", "m³"))


class AdapterPayloadTests(TestCase):
    def test_insumo_proprio_vai_completo(self):
        from app.adapters.composition_engine import _input_values_payload

        payload = _input_values_payload((
            InputValueInput("M0028", Decimal("1")),
            InputValueInput("PE-0001", Decimal("2"), "PR", own=True, group="EQ", unit="h"),
        ))
        self.assertEqual(payload["input_values"], [
            {"code": "M0028", "value": "1", "classification": None},
            {"code": "PE-0001", "value": "2", "classification": "PR", "own": True, "group": "EQ", "unit": "h"},
        ])
