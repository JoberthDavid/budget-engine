from types import SimpleNamespace

from django.test import TestCase
from rest_framework.test import APIClient

from app.models import (
    Budget,
    BudgetComposition,
    BudgetDomain,
    BudgetService,
    Project,
)
from bdi.models import BDI, BDIMethod, BudgetBDI


ALL_SCOPES = (
    "budgets:projects:read",
    "budgets:projects:create",
    "budgets:projects:update",
    "budgets:projects:delete",
    "budgets:budgets:read",
    "budgets:budgets:create",
    "budgets:budgets:update",
    "budgets:budgets:delete",
)

BUDGET_PAYLOAD = {
    "description": "Conservação BR-060",
    "source_file_uf": "go",
    "methodology": "SC",
    "type_system": "ON",
    "monetary_base_date": "2023-01-01",
    "status": "DRAFT",
    "domains": [
        {"highway": "BR-060", "initial_km": "10.000", "final_km": "25.500", "snv": "060BGO0010"},
    ],
}


class BudgetApiTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate(*ALL_SCOPES)

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(
                is_authenticated=True,
                is_anonymous=False,
                username="user:test",
            ),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def create_project(self, code="PRJ-001"):
        response = self.client.post(
            "/projects",
            {"code": code, "description": "Projeto de teste"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def create_budget(self, project_id, **changes):
        response = self.client.post(
            f"/projects/{project_id}/budgets",
            {**BUDGET_PAYLOAD, **changes},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def set_status(self, budget_id, status):
        response = self.client.patch(
            f"/budgets/{budget_id}",
            {"status": status},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)


class ProjectApiTests(BudgetApiTestCase):
    def test_requires_scope(self):
        self.authenticate("budgets:budgets:read")

        response = self.client.get("/projects")

        self.assertEqual(response.status_code, 403)

    def test_create_and_list_projects(self):
        project = self.create_project()

        self.assertEqual(project["code"], "PRJ-001")
        self.assertEqual(project["description"], "Projeto de teste")
        self.assertEqual(project["budget_count"], 0)
        self.assertEqual(Project.objects.get().name, "Projeto de teste")

        listed = self.client.get("/projects").json()

        self.assertEqual([item["code"] for item in listed], ["PRJ-001"])

    def test_duplicate_code_is_rejected(self):
        self.create_project()

        response = self.client.post(
            "/projects",
            {"code": "PRJ-001", "description": "Outro"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("code", response.json()["details"])

    def test_project_with_budgets_cannot_be_deleted(self):
        project = self.create_project()
        self.create_budget(project["id"])

        response = self.client.delete(f"/projects/{project['id']}")

        self.assertEqual(response.status_code, 409)
        self.assertTrue(Project.objects.exists())

    def test_empty_project_can_be_deleted(self):
        project = self.create_project()

        response = self.client.delete(f"/projects/{project['id']}")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Project.objects.exists())


class BudgetLifecycleTests(BudgetApiTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project()

    def test_create_budget_starts_as_draft_with_domains(self):
        budget = self.create_budget(self.project["id"])

        self.assertEqual(budget["project_id"], self.project["id"])
        self.assertEqual(budget["status"], "DRAFT")
        self.assertEqual(budget["source_file_uf"], "GO")
        self.assertEqual(budget["monetary_base_date"], "2023-01-01")
        self.assertEqual(budget["domains"][0]["final_km"], "25.500")
        self.assertEqual(budget["services"], [])

        listed = self.client.get(f"/projects/{self.project['id']}/budgets").json()
        self.assertEqual([item["id"] for item in listed], [budget["id"]])

    def test_new_budget_cannot_start_active(self):
        response = self.client.post(
            f"/projects/{self.project['id']}/budgets",
            {**BUDGET_PAYLOAD, "status": "ACTIVE"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("status", response.json()["details"])

    def test_domains_are_replaced_on_patch(self):
        budget = self.create_budget(self.project["id"])

        response = self.client.patch(
            f"/budgets/{budget['id']}",
            {"domains": [{"highway": "BR-153", "snv": "153BGO0100"}]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            list(BudgetDomain.objects.values_list("highway", flat=True)),
            ["BR-153"],
        )

    def test_final_km_before_initial_km_is_rejected(self):
        response = self.client.post(
            f"/projects/{self.project['id']}/budgets",
            {**BUDGET_PAYLOAD, "domains": [{"highway": "BR-060", "initial_km": "20", "final_km": "10"}]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_price_base_is_locked_while_active(self):
        budget = self.create_budget(self.project["id"])
        self.set_status(budget["id"], "ACTIVE")

        response = self.client.patch(
            f"/budgets/{budget['id']}",
            {"monetary_base_date": "2024-01-01", "description": "Novo nome"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("monetary_base_date", response.json()["details"])

        # De volta ao rascunho, a base de preços pode mudar.
        self.set_status(budget["id"], "DRAFT")

        response = self.client.patch(
            f"/budgets/{budget['id']}",
            {"monetary_base_date": "2024-01-01"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["monetary_base_date"], "2024-01-01")

    def test_draft_cannot_jump_to_finalized(self):
        budget = self.create_budget(self.project["id"])

        response = self.client.patch(
            f"/budgets/{budget['id']}",
            {"status": "FINALIZED"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_finalized_budget_is_read_only(self):
        budget = self.create_budget(self.project["id"])
        service = self.client.post(
            f"/budgets/{budget['id']}/services",
            {"code": "S1", "description": "Roçada", "unit": "ha", "quantity": "10"},
            format="json",
        ).json()
        self.set_status(budget["id"], "ACTIVE")
        # Finalizar pelo PATCH é recusado (13, passo 3: só pela finalização).
        self.assertEqual(
            self.client.patch(f"/budgets/{budget['id']}", {"status": "FINALIZED"}, format="json").status_code, 400
        )
        Budget.objects.filter(pk=budget["id"]).update(status=Budget.Status.FINALIZED)

        attempts = [
            self.client.patch(f"/budgets/{budget['id']}", {"description": "x"}, format="json"),
            self.client.delete(f"/budgets/{budget['id']}"),
            self.client.post(
                f"/budgets/{budget['id']}/services",
                {"code": "S2", "description": "Capina", "unit": "ha", "quantity": "1"},
                format="json",
            ),
            self.client.patch(f"/services/{service['id']}", {"quantity": "2"}, format="json"),
            self.client.post(
                f"/services/{service['id']}/compositions",
                {"composition_id": "0919013", "reference_base_date": "2023-01-01", "factor": "1"},
                format="json",
            ),
        ]

        self.assertEqual([response.status_code for response in attempts], [409] * 5)
        self.assertEqual(self.client.get(f"/budgets/{budget['id']}").status_code, 200)

    def test_only_draft_budget_can_be_deleted(self):
        budget = self.create_budget(self.project["id"])
        self.set_status(budget["id"], "ACTIVE")

        response = self.client.delete(f"/budgets/{budget['id']}")

        self.assertEqual(response.status_code, 409)

    def test_deleting_draft_budget_removes_its_content(self):
        budget = self.create_budget(self.project["id"])
        service = self.client.post(
            f"/budgets/{budget['id']}/services",
            {"code": "S1", "description": "Roçada", "unit": "ha", "quantity": "10"},
            format="json",
        ).json()
        self.client.post(
            f"/services/{service['id']}/compositions",
            {"composition_id": "0919013", "reference_base_date": "2023-01-01", "factor": "1"},
            format="json",
        )

        response = self.client.delete(f"/budgets/{budget['id']}")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Budget.objects.exists())
        self.assertFalse(BudgetService.objects.exists())
        self.assertFalse(BudgetComposition.objects.exists())
        self.assertFalse(BudgetDomain.objects.exists())


class BudgetContentTests(BudgetApiTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project()
        self.budget = self.create_budget(self.project["id"])

    def add_service(self, code="S1"):
        response = self.client.post(
            f"/budgets/{self.budget['id']}/services",
            {"code": code, "description": "Roçada manual", "unit": "ha", "quantity": "12.5"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_services_and_compositions_appear_in_budget_detail(self):
        service = self.add_service()

        response = self.client.post(
            f"/services/{service['id']}/compositions",
            {"composition_id": "0919013", "reference_base_date": "2023-01-01", "factor": "1"},
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        composition = response.json()
        self.assertIsNone(composition["budget_bdi_id"])
        self.assertEqual(composition["label"], 1)

        detail = self.client.get(f"/budgets/{self.budget['id']}").json()

        self.assertEqual(detail["services"][0]["label"], 1)
        self.assertEqual(detail["services"][0]["quantity"], "12.500000")
        self.assertEqual(
            detail["services"][0]["compositions"][0]["composition_id"],
            "0919013",
        )

    def add_composition(self, service, composition_id, reference_base_date):
        return self.client.post(
            f"/services/{service['id']}/compositions",
            {
                "composition_id": composition_id,
                "reference_base_date": reference_base_date,
                "factor": "1",
            },
            format="json",
        )

    def test_composition_unit_is_persisted_and_returned(self):
        service = self.add_service()
        response = self.client.post(
            f"/services/{service['id']}/compositions",
            {
                "composition_id": "0919013",
                "unit": "m²",
                "reference_base_date": "2023-01-01",
                "factor": "1",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["unit"], "m²")
        self.assertEqual(BudgetComposition.objects.get().unit, "m²")

        detail = self.client.get(f"/budgets/{self.budget['id']}").json()
        self.assertEqual(detail["services"][0]["compositions"][0]["unit"], "m²")

    def test_factor_preserves_ten_decimal_places_on_create_patch_and_detail(self):
        service = self.add_service()
        created = self.client.post(
            f"/services/{service['id']}/compositions",
            {
                "composition_id": "0919013",
                "reference_base_date": "2023-01-01",
                "factor": "1.1234567891",
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        composition = created.json()
        self.assertEqual(composition["factor"], "1.1234567891")

        patched = self.client.patch(
            f"/budget-compositions/{composition['id']}",
            {"factor": "2.9876543219"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200, patched.content)
        self.assertEqual(patched.json()["factor"], "2.9876543219")

        detail = self.client.get(f"/budgets/{self.budget['id']}").json()
        self.assertEqual(
            detail["services"][0]["compositions"][0]["factor"],
            "2.9876543219",
        )

    def test_same_composition_keeps_one_reference_date_in_the_budget(self):
        first = self.add_service("S1")
        second = self.add_service("S2")

        self.assertEqual(
            self.add_composition(first, "4915757", "2023-07-01").status_code,
            201,
        )

        # Mesma data-base em outro serviço: aceita.
        self.assertEqual(
            self.add_composition(second, "4915757", "2023-07-01").status_code,
            201,
        )

        response = self.add_composition(second, "4915757", "2017-01-01")

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(
            "já está neste orçamento com data-base de referência jul/2023",
            str(response.json()),
        )
        self.assertEqual(
            BudgetComposition.objects.filter(composition_id="4915757").count(),
            2,
        )

        # Outras composições continuam livres para usar outra data-base.
        self.assertEqual(
            self.add_composition(second, "1416201", "2017-01-01").status_code,
            201,
        )

    def test_same_composition_in_another_budget_may_use_another_date(self):
        service = self.add_service()
        self.add_composition(service, "4915757", "2023-07-01")

        other = self.create_budget(self.project["id"])
        other_service = self.client.post(
            f"/budgets/{other['id']}/services",
            {"code": "S1", "description": "Roçada", "unit": "ha", "quantity": "1"},
            format="json",
        ).json()

        self.assertEqual(
            self.add_composition(other_service, "4915757", "2017-01-01").status_code,
            201,
        )

    def test_patch_cannot_split_reference_dates_of_a_composition(self):
        service = self.add_service()
        first = self.add_composition(service, "4915757", "2023-07-01").json()
        self.add_composition(service, "4915757", "2023-07-01")

        response = self.client.patch(
            f"/budget-compositions/{first['id']}",
            {"reference_base_date": "2017-01-01"},
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.content)

        # Sozinha no orçamento, a composição pode trocar de data-base.
        lonely = self.add_composition(service, "1416201", "2023-07-01").json()
        response = self.client.patch(
            f"/budget-compositions/{lonely['id']}",
            {"reference_base_date": "2017-01-01"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        # Trocar só o fator não esbarra na regra.
        response = self.client.patch(
            f"/budget-compositions/{first['id']}",
            {"factor": "2"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_bdi_from_another_budget_is_rejected(self):
        service = self.add_service()
        other_budget = Budget.objects.create(
            project_id=self.project["id"],
            source_file_uf="GO",
            methodology="SC",
            type_system="ON",
            monetary_base_date="2023-01-01",
        )
        bdi = BDI.objects.create(
            name="BDI",
            slug="bdi",
            method=BDIMethod.objects.create(method="SICRO"),
        )
        foreign = BudgetBDI.objects.create(budget=other_budget, bdi=bdi)
        own = BudgetBDI.objects.create(budget_id=self.budget["id"], bdi=bdi)

        rejected = self.client.post(
            f"/services/{service['id']}/compositions",
            {
                "composition_id": "0919013",
                "reference_base_date": "2023-01-01",
                "factor": "1",
                "budget_bdi_id": foreign.id,
            },
            format="json",
        )
        accepted = self.client.post(
            f"/services/{service['id']}/compositions",
            {
                "composition_id": "0919013",
                "reference_base_date": "2023-01-01",
                "factor": "1",
                "budget_bdi_id": own.id,
            },
            format="json",
        )

        self.assertEqual(rejected.status_code, 400)
        self.assertIn("budget_bdi_id", rejected.json()["details"])
        self.assertEqual(accepted.status_code, 201, accepted.content)
        self.assertEqual(accepted.json()["budget_bdi_id"], own.id)

    def test_update_and_delete_service_and_composition(self):
        service = self.add_service()
        composition = self.client.post(
            f"/services/{service['id']}/compositions",
            {"composition_id": "0919013", "reference_base_date": "2023-01-01", "factor": "1"},
            format="json",
        ).json()

        patched = self.client.patch(
            f"/budget-compositions/{composition['id']}",
            {"factor": "0.5"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["factor"], "0.5000000000")

        renamed = self.client.patch(
            f"/services/{service['id']}",
            {"description": "Roçada mecanizada"},
            format="json",
        )
        self.assertEqual(renamed.json()["description"], "Roçada mecanizada")

        self.assertEqual(self.client.delete(f"/budget-compositions/{composition['id']}").status_code, 204)
        self.assertEqual(self.client.delete(f"/services/{service['id']}").status_code, 204)
        self.assertFalse(BudgetService.objects.exists())


class BudgetBDILinkTests(BudgetApiTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project()
        self.budget = self.create_budget(self.project["id"])
        method = BDIMethod.objects.create(method="SICRO")
        self.bdi = BDI.objects.create(name="BDI padrão", slug="bdi-padrao", method=method)
        self.other_bdi = BDI.objects.create(name="BDI reduzido", slug="bdi-reduzido", method=method)

    def link(self, bdi_id):
        return self.client.post(
            f"/budgets/{self.budget['id']}/bdis",
            {"bdi_id": bdi_id},
            format="json",
        )

    def add_composition(self, budget_bdi_id):
        service = self.client.post(
            f"/budgets/{self.budget['id']}/services",
            {"code": "S1", "description": "Roçada", "unit": "ha", "quantity": "1"},
            format="json",
        ).json()
        response = self.client.post(
            f"/services/{service['id']}/compositions",
            {
                "composition_id": "0919013",
                "reference_base_date": "2023-01-01",
                "factor": "1",
                "budget_bdi_id": budget_bdi_id,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_link_bdi_and_use_it_in_a_composition(self):
        response = self.link(self.bdi.id)

        self.assertEqual(response.status_code, 201, response.content)
        link = response.json()
        self.assertEqual(link["bdi_id"], self.bdi.id)
        self.assertEqual(link["bdi_name"], "BDI padrão")
        self.assertEqual(link["composition_count"], 0)

        composition = self.add_composition(link["id"])
        self.assertEqual(composition["budget_bdi_id"], link["id"])

        detail = self.client.get(f"/budgets/{self.budget['id']}").json()
        self.assertEqual([item["id"] for item in detail["bdis"]], [link["id"]])
        self.assertEqual(detail["bdis"][0]["composition_count"], 1)

    def test_imported_transport_follows_the_bdi_of_its_composition(self):
        from app.models import BudgetComposition

        first = self.link(self.bdi.id).json()
        second = self.link(self.other_bdi.id).json()
        composition = self.add_composition(first["id"])
        parent = BudgetComposition.objects.get(pk=composition["id"])
        transport = BudgetComposition.objects.create(
            budget=parent.budget, service=parent.service, budget_bdi_id=first["id"],
            composition_id="5914359", unit="tkm", reference_base_date=parent.reference_base_date,
            factor="2", transport_parent=parent,
        )

        response = self.client.patch(
            f"/budget-compositions/{composition['id']}", {"budget_bdi_id": second["id"]}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        transport.refresh_from_db()
        self.assertEqual(transport.budget_bdi_id, second["id"])

    def test_link_brings_the_bdi_percent_over_direct_cost(self):
        from decimal import Decimal

        from bdi.models import BDIQuota

        BDIQuota.objects.create(
            bdi=self.bdi, group="A", description="ADMINISTRAÇÃO CENTRAL",
            percentage=Decimal("3.000000"), variable="AC", base="CD",
        )
        BDIQuota.objects.create(
            bdi=self.bdi, group="D", description="LUCRO",
            percentage=Decimal("8.000000"), variable="L", base="CD",
        )
        link = self.link(self.bdi.id).json()
        self.assertEqual(link["bdi_percent"], "11.0000")
        detail = self.client.get(f"/budgets/{self.budget['id']}").json()
        self.assertEqual(detail["bdis"][0]["bdi_percent"], "11.0000")

        listed = self.client.get(f"/budgets/{self.budget['id']}/bdis").json()
        self.assertEqual(listed, detail["bdis"])

    def test_same_bdi_cannot_be_linked_twice(self):
        self.assertEqual(self.link(self.bdi.id).status_code, 201)

        response = self.link(self.bdi.id)

        self.assertEqual(response.status_code, 400)
        self.assertIn("bdi_id", response.json()["details"])

    def test_unknown_bdi_is_rejected(self):
        response = self.link(9999)

        self.assertEqual(response.status_code, 400)
        self.assertIn("bdi_id", response.json()["details"])

    def test_unlink_only_when_no_composition_uses_it(self):
        used = self.link(self.bdi.id).json()
        free = self.link(self.other_bdi.id).json()
        self.add_composition(used["id"])

        blocked = self.client.delete(f"/budget-bdis/{used['id']}")
        self.assertEqual(blocked.status_code, 409)

        self.assertEqual(self.client.delete(f"/budget-bdis/{free['id']}").status_code, 204)
        self.assertEqual(
            list(BudgetBDI.objects.values_list("id", flat=True)),
            [used["id"]],
        )

    def test_finalized_budget_cannot_change_its_bdis(self):
        link = self.link(self.bdi.id).json()
        Budget.objects.filter(pk=self.budget["id"]).update(status=Budget.Status.FINALIZED)

        self.assertEqual(self.link(self.other_bdi.id).status_code, 409)
        self.assertEqual(self.client.delete(f"/budget-bdis/{link['id']}").status_code, 409)
        self.assertEqual(self.client.get(f"/budgets/{self.budget['id']}/bdis").status_code, 200)

    def test_linking_requires_update_scope(self):
        self.authenticate("budgets:budgets:read")

        self.assertEqual(self.client.get(f"/budgets/{self.budget['id']}/bdis").status_code, 200)
        self.assertEqual(self.link(self.bdi.id).status_code, 403)
