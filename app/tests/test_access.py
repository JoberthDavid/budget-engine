"""Dono, equipe e comentários: cada usuário vê só o que é dele ou das equipes."""

from io import StringIO
from types import SimpleNamespace

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from app.models import Budget, BudgetComment, BudgetService, Project

ALL = [
    "budgets:projects:read", "budgets:projects:create", "budgets:projects:update", "budgets:projects:delete",
    "budgets:budgets:read", "budgets:budgets:update", "budgets:calculate",
    "budgets:comments:create", "budgets:comments:resolve",
]  # fmt: skip


def client_for(user_id, *, teams=(), scopes=ALL, superuser=False, email=None):
    client = APIClient()
    client.force_authenticate(
        user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username=f"user:{user_id}"),
        token={
            "sub": f"user:{user_id}",
            "scope": list(scopes),
            "teams": list(teams),
            "superuser": superuser,
            "email": email or f"u{user_id}@example.com",
        },
    )
    return client


def budget_for(project):
    return Budget.objects.create(
        project=project, source_file_uf="DF", methodology="SC", type_system="ON", monetary_base_date="2023-07-01"
    )


class AccessTests(TestCase):
    def setUp(self):
        self.mine = Project.objects.create(code="P1", name="Meu", owner_user_id=1)
        self.team = Project.objects.create(code="P2", name="Da equipe", owner_user_id=2, team_id=5)
        self.other = Project.objects.create(code="P3", name="De outro", owner_user_id=3)
        self.other_budget = budget_for(self.other)
        self.team_budget = budget_for(self.team)
        self.ana = client_for(1, teams=[5])

    def test_lista_so_os_meus_e_os_das_equipes(self):
        codes = [item["code"] for item in self.ana.get("/projects").json()]
        self.assertEqual(codes, ["P1", "P2"])
        admin = client_for(9, superuser=True)
        self.assertEqual(len(admin.get("/projects").json()), 3)

    def test_o_que_nao_ve_responde_404(self):
        self.assertEqual(self.ana.get(f"/projects/{self.other.pk}").status_code, 404)
        self.assertEqual(self.ana.get(f"/budgets/{self.other_budget.pk}").status_code, 404)
        self.assertEqual(self.ana.get(f"/budgets/{self.other_budget.pk}/transports").status_code, 404)
        service = BudgetService.objects.create(
            budget=self.other_budget, code="S", description="S", unit="m", quantity=1
        )
        self.assertEqual(self.ana.patch(f"/services/{service.pk}", {"quantity": "2"}, format="json").status_code, 404)
        self.assertEqual(self.ana.get(f"/budgets/{self.team_budget.pk}").status_code, 200)

    def test_cria_com_dono_e_equipe_so_das_minhas(self):
        created = self.ana.post("/projects", {"code": "P9", "description": "Novo", "team_id": 5}, format="json")
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual((created.json()["owner_user_id"], created.json()["team_id"]), (1, 5))
        self.assertEqual(created.json()["owner_email"], "u1@example.com")
        foreign = self.ana.post("/projects", {"code": "P8", "description": "X", "team_id": 7}, format="json")
        self.assertEqual(foreign.status_code, 400)

    def test_so_o_dono_exclui_ou_muda_a_equipe(self):
        # Ana é da equipe 5, mas o projeto é do usuário 2.
        self.assertEqual(self.ana.patch(f"/projects/{self.team.pk}", {"description": "Novo nome"}, format="json").status_code, 200)
        self.assertEqual(self.ana.patch(f"/projects/{self.team.pk}", {"team_id": None}, format="json").status_code, 403)
        self.assertEqual(self.ana.delete(f"/projects/{self.team.pk}").status_code, 403)
        owner = client_for(2, teams=[5])
        self.assertEqual(owner.patch(f"/projects/{self.team.pk}", {"team_id": None}, format="json").status_code, 200)
        self.assertEqual(self.ana.get(f"/projects/{self.team.pk}").status_code, 404)

    def test_calculo_de_orcamento_de_outro_usuario(self):
        response = self.ana.post(
            "/budgets/calculate",
            {
                "budget_id": str(self.other_budget.pk), "project_id": str(self.other.pk), "source_file_uf": "DF",
                "methodology": "SC", "type_system": "ON", "monetary_base_date": "2023-07-01", "services": [],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 404)

    def test_comando_atribui_projetos_sem_dono(self):
        orphan = Project.objects.create(code="P0", name="Antigo")
        out = StringIO()
        call_command("atribuir_dono_projetos", "--usuario-id", "1", "--email", "eu@example.com", stdout=out)
        orphan.refresh_from_db()
        self.assertEqual((orphan.owner_user_id, orphan.owner_email), (1, "eu@example.com"))
        self.assertIn("1 projeto(s)", out.getvalue())
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.owner_email, "")


class CommentTests(TestCase):
    def setUp(self):
        project = Project.objects.create(code="P1", name="Meu", owner_user_id=1, team_id=5)
        self.budget = budget_for(project)
        self.service = BudgetService.objects.create(
            budget=self.budget, code="001", description="Tapa buraco", unit="m3", quantity=1
        )
        self.url = f"/budgets/{self.budget.pk}/comments"
        self.reviewer = client_for(
            7, teams=[5], scopes=["budgets:budgets:read", "budgets:comments:create"], email="rev@example.com"
        )
        self.owner = client_for(1, teams=[5], email="orc@example.com")

    def test_revisor_comenta_e_orcamentista_aceita(self):
        created = self.reviewer.post(
            self.url, {"text": "Rever a quantidade", "service_id": self.service.pk}, format="json"
        )
        self.assertEqual(created.status_code, 201, created.content)
        comment = created.json()
        self.assertEqual((comment["author_email"], comment["status"], comment["service_code"]),
                         ("rev@example.com", "OPEN", "001"))

        # O revisor não resolve.
        detail = f"{self.url}/{comment['id']}"
        self.assertEqual(self.reviewer.patch(detail, {"status": "ACCEPTED"}, format="json").status_code, 403)

        resolved = self.owner.patch(detail, {"status": "ACCEPTED", "response": "Corrigido"}, format="json")
        self.assertEqual(resolved.status_code, 200, resolved.content)
        self.assertEqual((resolved.json()["status"], resolved.json()["resolved_by_email"]),
                         ("ACCEPTED", "orc@example.com"))
        self.assertEqual(len(self.owner.get(self.url, {"status": "open"}).json()), 0)
        self.assertEqual(len(self.owner.get(self.url).json()), 1)

        reopened = self.owner.patch(detail, {"status": "OPEN"}, format="json").json()
        self.assertIsNone(reopened["resolved_at"])

    def test_validacoes_e_visibilidade(self):
        other = BudgetService.objects.create(
            budget=budget_for(Project.objects.create(code="P2", name="X", owner_user_id=1)),
            code="X", description="X", unit="m", quantity=1,
        )
        response = self.owner.post(self.url, {"text": "x", "service_id": other.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        outsider = client_for(8, scopes=["budgets:budgets:read", "budgets:comments:create"])
        self.assertEqual(outsider.post(self.url, {"text": "x"}, format="json").status_code, 404)
        self.assertEqual(BudgetComment.objects.count(), 0)


class ProjectCodeTests(TestCase):
    """O código do projeto é único por dono e por equipe, não no sistema todo."""

    def setUp(self):
        Project.objects.create(code="BR-020", name="Do Bruno", owner_user_id=2, team_id=7)
        self.ana = client_for(1, teams=[5])

    def _create(self, client, code, team_id=None):
        return client.post("/projects", {"code": code, "description": "X", "team_id": team_id}, format="json")

    def test_outro_usuario_pode_usar_o_mesmo_codigo(self):
        self.assertEqual(self._create(self.ana, "BR-020").status_code, 201)

    def test_o_mesmo_dono_nao_repete_o_codigo(self):
        self.assertEqual(self._create(self.ana, "P1").status_code, 201)
        response = self._create(self.ana, "P1")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Você já tem um projeto com este código.", str(response.json()))

    def test_a_equipe_nao_repete_o_codigo(self):
        carla = client_for(3, teams=[7])
        response = self._create(carla, "BR-020", team_id=7)
        self.assertEqual(response.status_code, 400)
        self.assertIn("A equipe já tem um projeto com este código.", str(response.json()))
        self.assertEqual(self._create(carla, "BR-020").status_code, 201)

    def test_mover_para_equipe_que_ja_tem_o_codigo(self):
        carla = client_for(3, teams=[7])
        created = self._create(carla, "BR-020").json()
        response = carla.patch(f"/projects/{created['id']}", {"team_id": 7}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_editar_sem_mudar_o_codigo(self):
        created = self._create(self.ana, "P1", team_id=5).json()
        response = self.ana.patch(f"/projects/{created['id']}", {"description": "Novo"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
