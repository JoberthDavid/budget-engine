"""
UC-01: manter projetos e orçamentos.

    GET, POST           /projects
    GET, PUT, DELETE    /projects/<id>
    GET, POST           /projects/<id>/budgets
    GET, PATCH, DELETE  /budgets/<id>             (GET traz serviços e composições)
    POST                /budgets/<id>/services
    PATCH, DELETE       /services/<id>
    POST                /services/<id>/compositions
    PATCH, DELETE       /budget-compositions/<id>
    GET, POST           /budgets/<id>/bdis        (vincula um BDI cadastrado)
    DELETE              /budget-bdis/<id>         (desvincula)

Regras:

- orçamento finalizado (FINALIZED) é somente leitura: qualquer
  alteração dele, dos serviços ou das composições responde 409;
- só orçamento em rascunho (DRAFT) pode ser excluído; serviços,
  composições e trechos vão junto;
- projeto com orçamentos não pode ser excluído;
- um BDI usado por composições do orçamento não pode ser
  desvinculado (409); o vínculo aparece em "bdis" no detalhe;
- o total do orçamento não é guardado: ele vem do cálculo, refeito
  a cada pedido.
"""

from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from ner.models import BudgetMowingWorkload

from app.api.budget_permissions import (
    HasBudgetBDIScope,
    HasBudgetContentScope,
    HasBudgetListScope,
    HasBudgetObjectScope,
    HasProjectListScope,
    HasProjectObjectScope,
)
from app.api.budget_serializers import (
    BudgetBDISerializer,
    BudgetCompositionSerializer,
    BudgetDetailSerializer,
    BudgetSerializer,
    BudgetServiceSerializer,
    ProjectSerializer,
)
from app.models import (
    Budget,
    BudgetComposition,
    BudgetService,
    Project,
)
from bdi.models import BudgetBDI
from security.access import principal
from security.authentication import ManifoldJWTAuthentication


FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."


def _finalized_conflict():
    return Response(
        {"detail": FINALIZED_DETAIL},
        status=status.HTTP_409_CONFLICT,
    )


def _budget_detail_queryset():
    return Budget.objects.select_related(
        "mowing_workload__calculation",
        "mowing_workload__location",
    ).prefetch_related(
        "mowing_workload__calculation__stations",
        "budget_domains",
        "service_groups",
        Prefetch(
            "services",
            queryset=BudgetService.objects.prefetch_related("compositions__fit_configuration"),
        ),
        Prefetch(
            "budget_bdis",
            queryset=BudgetBDI.objects.select_related("bdi").order_by("id"),
        ),
    )


def _check_team(who, team_id) -> None:
    """Equipe só se o usuário participa dela (superusuário: qualquer uma)."""
    if team_id is None or who.superuser or team_id in who.teams:
        return
    raise ValidationError({"team_id": ["Você não participa desta equipe."]})


def _code_conflict(message="Você já tem um projeto com este código."):
    # Mesmo formato dos demais 400 (app.api.exceptions).
    raise ValidationError({"code": [message]})


def _check_code(code, *, owner_user_id, team_id, exclude_pk=None) -> None:
    """O código é único por dono e, se o projeto tem equipe, na equipe.

    As restrições do banco (Project.Meta.constraints) garantem o mesmo;
    aqui a mensagem diz qual das duas bateu."""
    others = Project.objects.exclude(pk=exclude_pk).filter(code=code)
    # Projetos sem dono (antigos ou criados por token sem usuário) contam
    # como um mesmo dono: o banco não compara os nulos entre si.
    same_owner = (
        others.filter(owner_user_id=owner_user_id)
        if owner_user_id is not None
        else others.filter(owner_user_id__isnull=True)
    )
    if same_owner.exists():
        _code_conflict()
    if team_id is not None and others.filter(team_id=team_id).exists():
        _code_conflict("A equipe já tem um projeto com este código.")


# ============================================================
# PROJETOS
# ============================================================


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasProjectListScope])
def projects(request):
    who = principal(request)
    if request.method == "GET":
        queryset = (
            Project.objects
            .filter(who.project_filter())
            .annotate(budget_count=Count("budgets"))
            .order_by("code")
        )
        return Response(ProjectSerializer(queryset, many=True).data)

    serializer = ProjectSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    _check_team(who, serializer.validated_data.get("team_id"))
    _check_code(
        serializer.validated_data["code"],
        owner_user_id=who.user_id,
        team_id=serializer.validated_data.get("team_id"),
    )

    try:
        project = serializer.save(owner_user_id=who.user_id, owner_email=who.email)
    except IntegrityError:
        _code_conflict()

    return Response(
        ProjectSerializer(project).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET", "PUT", "PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasProjectObjectScope])
def project_detail(request, project_id):
    project = get_object_or_404(Project, pk=project_id)

    if request.method == "GET":
        return Response(ProjectSerializer(project).data)

    if request.method == "DELETE":
        if not principal(request).owns(project):
            return Response(
                {"detail": "Só o dono do projeto pode excluí-lo ou mudar a equipe."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if project.budgets.exists():
            return Response(
                {"detail": "Projeto com orçamentos não pode ser excluído."},
                status=status.HTTP_409_CONFLICT,
            )

        project.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    who = principal(request)
    changing_team = (
        isinstance(request.data, dict)
        and "team_id" in request.data
        and request.data.get("team_id") != project.team_id
    )
    if changing_team:
        if not who.owns(project):
            return Response(
                {"detail": "Só o dono do projeto pode excluí-lo ou mudar a equipe."},
                status=status.HTTP_403_FORBIDDEN,
            )

    serializer = ProjectSerializer(
        project,
        data=request.data,
        partial=request.method == "PATCH",
    )
    serializer.is_valid(raise_exception=True)
    if "team_id" in serializer.validated_data:
        _check_team(who, serializer.validated_data["team_id"])
    _check_code(
        serializer.validated_data.get("code", project.code),
        owner_user_id=project.owner_user_id,
        team_id=serializer.validated_data.get("team_id", project.team_id),
        exclude_pk=project.pk,
    )

    try:
        project = serializer.save()
    except IntegrityError:
        _code_conflict()

    return Response(ProjectSerializer(project).data)


# ============================================================
# ORÇAMENTOS
# ============================================================


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetListScope])
def project_budgets(request, project_id):
    project = get_object_or_404(Project, pk=project_id)

    if request.method == "GET":
        queryset = (
            project.budgets
            .prefetch_related("budget_domains")
            .order_by("id")
        )
        return Response(BudgetSerializer(queryset, many=True).data)

    serializer = BudgetSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        budget = serializer.save(project=project)

    budget = _budget_detail_queryset().get(pk=budget.pk)

    return Response(
        BudgetDetailSerializer(budget).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetObjectScope])
def budget_detail(request, budget_id):
    budget = get_object_or_404(_budget_detail_queryset(), pk=budget_id)

    if request.method == "GET":
        return Response(BudgetDetailSerializer(budget).data)

    if budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    if request.method == "DELETE":
        if budget.status != Budget.Status.DRAFT:
            return Response(
                {"detail": "Só orçamento em rascunho pode ser excluído."},
                status=status.HTTP_409_CONFLICT,
            )

        with transaction.atomic():
            budget.compositions.all().delete()
            budget.services.all().delete()
            budget.budget_domains.all().delete()
            budget.budget_bdis.all().delete()
            BudgetMowingWorkload.objects.filter(budget=budget).delete()
            budget.quotation_links.all().delete()
            budget.delete()

        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = BudgetSerializer(
        budget,
        data=request.data,
        partial=True,
    )
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        serializer.save()

    budget = _budget_detail_queryset().get(pk=budget.pk)

    return Response(BudgetDetailSerializer(budget).data)


# ============================================================
# SERVIÇOS
# ============================================================


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetContentScope])
def budget_services(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)

    if budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    serializer = BudgetServiceSerializer(data=request.data, context={"budget": budget})
    serializer.is_valid(raise_exception=True)
    service = serializer.save(budget=budget)

    return Response(
        BudgetServiceSerializer(service).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetContentScope])
def service_detail(request, service_id):
    service = get_object_or_404(
        BudgetService.objects.select_related("budget"),
        pk=service_id,
    )

    if service.budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    if request.method == "DELETE":
        with transaction.atomic():
            service.compositions.all().delete()
            service.delete()

        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = BudgetServiceSerializer(
        service,
        data=request.data,
        partial=True,
        context={"budget": service.budget},
    )
    serializer.is_valid(raise_exception=True)
    service = serializer.save()

    return Response(BudgetServiceSerializer(service).data)


# ============================================================
# COMPOSIÇÕES DO ORÇAMENTO
# ============================================================


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetContentScope])
def service_compositions(request, service_id):
    service = get_object_or_404(
        BudgetService.objects.select_related("budget"),
        pk=service_id,
    )
    budget = service.budget

    if budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    serializer = BudgetCompositionSerializer(
        data=request.data,
        context={"budget": budget},
    )
    serializer.is_valid(raise_exception=True)
    composition = serializer.save(budget=budget, service=service)

    return Response(
        BudgetCompositionSerializer(composition).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetContentScope])
def composition_detail(request, composition_id):
    composition = get_object_or_404(
        BudgetComposition.objects.select_related("budget"),
        pk=composition_id,
    )
    budget = composition.budget

    if budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    if request.method == "DELETE":
        composition.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = BudgetCompositionSerializer(
        composition,
        data=request.data,
        partial=True,
        context={"budget": budget},
    )
    serializer.is_valid(raise_exception=True)
    composition = serializer.save()

    return Response(BudgetCompositionSerializer(composition).data)


# ============================================================
# BDIS DO ORÇAMENTO
# ============================================================


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetBDIScope])
def budget_bdis(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)

    if request.method == "GET":
        links = budget.budget_bdis.select_related("bdi").order_by("id")
        return Response(BudgetBDISerializer(links, many=True).data)

    if budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    serializer = BudgetBDISerializer(
        data=request.data,
        context={"budget": budget},
    )
    serializer.is_valid(raise_exception=True)

    try:
        with transaction.atomic():
            link = serializer.save(budget=budget)
    except IntegrityError:
        # Pedido simultâneo com o mesmo BDI.
        raise ValidationError(
            {"bdi_id": ["Este BDI já está vinculado ao orçamento."]}
        )

    return Response(
        BudgetBDISerializer(link).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetBDIScope])
def budget_bdi_detail(request, budget_bdi_id):
    link = get_object_or_404(
        BudgetBDI.objects.select_related("budget"),
        pk=budget_bdi_id,
    )

    if link.budget.status == Budget.Status.FINALIZED:
        return _finalized_conflict()

    if link.compositions.exists():
        return Response(
            {
                "detail": (
                    "O BDI é usado por composições do orçamento. "
                    "Troque o BDI dessas composições antes de desvinculá-lo."
                )
            },
            status=status.HTTP_409_CONFLICT,
        )

    link.delete()

    return Response(status=status.HTTP_204_NO_CONTENT)
