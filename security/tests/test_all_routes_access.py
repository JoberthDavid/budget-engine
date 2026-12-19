"""Todas as rotas que apontam para algo de um projeto respondem 404 a quem
não vê o projeto (R2).

O teste percorre as URLs do Django. Toda rota com um id na URL precisa
estar classificada: ou aponta para algo com dono (projeto, orçamento,
serviço, composição, BDI do orçamento...) e entra na checagem, ou é um
cadastro compartilhado e entra em ``SHARED_ROUTES``. Uma rota nova com um
id que ninguém classificou reprova o teste, e quem a criou decide.
"""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from app.models import Budget, BudgetComment, BudgetComposition, BudgetService, BudgetServiceGroup, Project
from input_values.models import BudgetCompositionStructure, BudgetInputSubstitution, BudgetInputValue
from own_items.models import OwnItem
from reports.models import BudgetReport
from work_plans.models import WorkPlan
from bdi.models import BDI, BDIMethod, BudgetBDI
from security.permissions import HasScope

METHODS = ("get", "post", "put", "patch", "delete")

# Cadastros sem dono (security/access.py): todos os usuários com o escopo
# veem. Rota aqui não passa pela checagem de projeto.
SHARED_ROUTES = {
    "get-bdi",
    "supplier-detail",
    "location-detail",
    "quotation-detail",
}


def _patterns(patterns, prefix=""):
    for entry in patterns:
        if isinstance(entry, URLResolver):
            yield from _patterns(entry.url_patterns, prefix + str(entry.pattern))
        elif isinstance(entry, URLPattern):
            yield prefix + str(entry.pattern), entry


def api_routes():
    """(caminho, nome, métodos) das rotas da API, sem o admin."""
    for path, entry in _patterns(get_resolver().url_patterns):
        if path.startswith("admin/"):
            continue
        view_class = getattr(entry.callback, "cls", None)
        methods = [m for m in METHODS if view_class is not None and hasattr(view_class, m)]
        yield path, entry.name, methods


def client_for(user_id):
    client = APIClient()
    client.force_authenticate(
        user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username=f"user:{user_id}"),
        token={"sub": f"user:{user_id}", "scope": [], "teams": [], "superuser": False, "email": f"u{user_id}@x.com"},
    )
    return client


# Os escopos ficam de fora: o teste é sobre o dono do projeto, não sobre o
# que o perfil pode fazer.
@patch.object(HasScope, "has_required_scope", lambda self, request, scope: True)
class AllRoutesAccessTests(TestCase):
    def setUp(self):
        project = Project.objects.create(code="ALHEIO", name="De outro", owner_user_id=3)
        budget = Budget.objects.create(
            project=project, source_file_uf="DF", methodology="SC", type_system="ON",
            monetary_base_date="2023-07-01",
        )
        service = BudgetService.objects.create(budget=budget, code="S1", description="S", unit="m", quantity=1)
        composition = BudgetComposition.objects.create(
            budget=budget, service=service, composition_id="C1", reference_base_date="2023-07-01", factor=1
        )
        bdi = BDI.objects.create(name="BDI", slug="bdi", method=BDIMethod.objects.create(method="SICRO"))
        budget_bdi = BudgetBDI.objects.create(budget=budget, bdi=bdi)
        comment = BudgetComment.objects.create(budget=budget, text="x", author_user_id=3)
        group = BudgetServiceGroup.objects.create(budget=budget, code="01", description="G")
        plan = WorkPlan.objects.create(budget=budget, name="2026", start_date="2026-01-01", end_date="2026-12-31")
        input_value = BudgetInputValue.objects.create(budget=budget, code="M0001", group="MA", value=1)
        own_item = OwnItem.objects.create(kind="CO", code="PC-0001", description="x", unit="t", owner_user_id=3)
        structure = BudgetCompositionStructure.objects.create(
            budget=budget, code="C1", reference_base_date="2023-07-01", production=1
        )
        substitution = BudgetInputSubstitution.objects.create(
            budget=budget, group="MO", sicro_code="P0001", code="CT-MO-001", description="x", value=1
        )

        report = BudgetReport.objects.create(budget=budget, status=BudgetReport.Status.DONE, content=b"x")

        # Valor de cada id da URL: o objeto do projeto alheio.
        self.ids = {
            "project_id": project.pk,
            "budget_id": budget.pk,
            "service_id": service.pk,
            "composition_id": composition.pk,
            "budget_bdi_id": budget_bdi.pk,
            "comment_id": comment.pk,
            "link_id": 999999,
            "group_id": group.pk,
            "plan_id": plan.pk,
            "input_value_id": input_value.pk,
            "structure_id": structure.pk,
            "substitution_id": substitution.pk,
            "own_item_id": own_item.pk,
            "report_id": report.pk,
        }
        self.budget = budget
        self.outsider = client_for(1)
        self.owner = client_for(3)

    def _url(self, path):
        url = path
        for name, value in self.ids.items():
            for converter in ("int", "str"):
                url = url.replace(f"<{converter}:{name}>", str(value))
        return "/" + url

    def test_every_route_with_an_id_is_classified(self):
        unknown = []
        for path, name, _ in api_routes():
            if "<" not in path or name in SHARED_ROUTES:
                continue
            if "<" in self._url(path):
                unknown.append(f"{name}: {path}")
        self.assertEqual(unknown, [], "Rotas com id sem classificação (dono ou SHARED_ROUTES)")

    def test_outsider_gets_404_on_every_route_of_another_project(self):
        checked, failures = 0, []
        for path, name, methods in api_routes():
            if "<" not in path or name in SHARED_ROUTES:
                continue
            url = self._url(path)
            for method in methods:
                response = getattr(self.outsider, method)(url, {}, format="json")
                checked += 1
                if response.status_code != 404:
                    failures.append(f"{method.upper()} {url} ({name}): {response.status_code}")
        self.assertEqual(failures, [])
        self.assertGreater(checked, 30)

    def test_owner_reaches_the_same_get_routes(self):
        # Controle: os objetos existem; o 404 acima é do acesso.
        failures = []
        for path, name, methods in api_routes():
            if "<" not in path or name in SHARED_ROUTES or "get" not in methods:
                continue
            if name in {"budget-composition-transport", "budget-quotation-detail"}:
                continue  # ids fictícios no teste
            if name == "work-plan-calculation":
                continue  # chama o composition-engine
            response = self.owner.get(self._url(path))
            if response.status_code == 404:
                failures.append(f"GET {self._url(path)} ({name})")
        self.assertEqual(failures, [])

    def test_calculate_with_another_users_budget_in_the_body(self):
        response = self.outsider.post(
            "/budgets/calculate", {"budget_id": str(self.budget.pk), "services": []}, format="json"
        )
        self.assertEqual(response.status_code, 404)
