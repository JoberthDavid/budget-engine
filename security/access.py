"""Quem vê o quê no budget-engine.

O manifold manda no JWT o assunto (user:<id>), as equipes do usuário
("teams") e se ele é superusuário ("superuser"). Cada projeto tem um dono
(owner_user_id) e, opcionalmente, uma equipe (team_id). O usuário vê:

- os projetos dele;
- os projetos das equipes de que participa;
- tudo, se for superusuário.

Orçamentos, serviços, composições, BDIs do orçamento etc. seguem o
projeto. O que o usuário não vê responde 404, como se não existisse.
Os cadastros compartilhados (BDIs, cotações, fornecedores, locais) não têm
dono.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Q
from rest_framework.exceptions import NotFound


@dataclass(frozen=True)
class Principal:
    user_id: int | None
    email: str
    teams: frozenset[int]
    superuser: bool

    def project_filter(self, prefix: str = "") -> Q:
        if self.superuser:
            return Q()
        condition = Q(pk__in=[])
        if self.user_id is not None:
            condition |= Q(**{f"{prefix}owner_user_id": self.user_id})
        if self.teams:
            condition |= Q(**{f"{prefix}team_id__in": sorted(self.teams)})
        return condition

    def sees(self, project) -> bool:
        if self.superuser:
            return True
        if self.user_id is not None and project.owner_user_id == self.user_id:
            return True
        return project.team_id is not None and project.team_id in self.teams

    def owns(self, project) -> bool:
        return self.superuser or (self.user_id is not None and project.owner_user_id == self.user_id)


def principal(request) -> Principal:
    claims = request.auth if isinstance(request.auth, dict) else {}
    subject = str(claims.get("sub") or "")
    raw_id = subject.removeprefix("user:") if subject.startswith("user:") else ""
    teams = claims.get("teams") or []
    return Principal(
        user_id=int(raw_id) if raw_id.isdigit() else None,
        email=str(claims.get("email") or ""),
        teams=frozenset(int(team) for team in teams if str(team).isdigit()),
        superuser=claims.get("superuser") is True,
    )


NOT_FOUND = "Não encontrado."


def _project_id_for(kwargs: dict, url_name: str | None):
    """Projeto do objeto apontado pela URL; None se a URL não aponta para
    nada com dono (cadastros compartilhados) ou se o objeto não existe (a
    view responde o 404 dela)."""
    from app.models import Budget, BudgetComposition, BudgetService
    from bdi.models import BudgetBDI

    if "project_id" in kwargs:
        return kwargs["project_id"]
    if "budget_id" in kwargs:
        return Budget.objects.filter(pk=kwargs["budget_id"]).values_list("project_id", flat=True).first()
    if "service_id" in kwargs:
        return (
            BudgetService.objects.filter(pk=kwargs["service_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "budget_bdi_id" in kwargs:
        return (
            BudgetBDI.objects.filter(pk=kwargs["budget_bdi_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "group_id" in kwargs:
        from app.models import BudgetServiceGroup

        return (
            BudgetServiceGroup.objects.filter(pk=kwargs["group_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "plan_id" in kwargs:
        from work_plans.models import WorkPlan

        return (
            WorkPlan.objects.filter(pk=kwargs["plan_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "input_value_id" in kwargs:
        from input_values.models import BudgetInputValue

        return (
            BudgetInputValue.objects.filter(pk=kwargs["input_value_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "structure_id" in kwargs:
        from input_values.models import BudgetCompositionStructure

        return (
            BudgetCompositionStructure.objects.filter(pk=kwargs["structure_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "substitution_id" in kwargs:
        from input_values.models import BudgetInputSubstitution

        return (
            BudgetInputSubstitution.objects.filter(pk=kwargs["substitution_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if "report_id" in kwargs:
        from reports.models import BudgetReport

        return (
            BudgetReport.objects.filter(pk=kwargs["report_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    if url_name == "budget-composition-detail" and "composition_id" in kwargs:
        return (
            BudgetComposition.objects.filter(pk=kwargs["composition_id"])
            .values_list("budget__project_id", flat=True)
            .first()
        )
    return None


def check_access(request, view) -> None:
    """404 se a URL aponta para um projeto (ou algo dele) que o usuário não vê."""
    from app.models import Project

    if principal(request).superuser:
        return
    kwargs = getattr(view, "kwargs", None) or {}
    match = getattr(request, "resolver_match", None)
    project_id = _project_id_for(kwargs, getattr(match, "url_name", None))
    if project_id is None:
        return
    project = Project.objects.filter(pk=project_id).only("id", "owner_user_id", "team_id").first()
    if project is not None and not principal(request).sees(project):
        raise NotFound(NOT_FOUND)


def check_budget(request, budget_id) -> None:
    """Para quem recebe o orçamento no corpo (POST budgets/calculate)."""
    from app.models import Budget

    if budget_id is None or not str(budget_id).isdigit() or principal(request).superuser:
        return
    budget = Budget.objects.select_related("project").filter(pk=int(budget_id)).first()
    if budget is not None and not principal(request).sees(budget.project):
        raise NotFound(NOT_FOUND)
