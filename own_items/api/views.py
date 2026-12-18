"""Itens próprios (UC-19).

GET    own-items                     itens que o usuário vê (?kind, ?search,
                                     ?active, ?team_id, ?project_id: só os que o
                                     projeto pode usar)
POST   own-items                     {"kind", "code"?, "description", "unit",
                                     "unit_mass"?, "team_id"?}: sem código, usa
                                     o sugerido; sem team_id, item pessoal
GET    own-items/next-code           ?kind=MA|EQ|MO&team_id=: código sugerido
GET    own-items/<id>                o item
PATCH  own-items/<id>                {"code", "description", "unit", "unit_mass",
                                     "active"}; código só muda se o item não
                                     tem preço nem uso em estrutura
DELETE own-items/<id>                409 se tem preço ou uso: inative

GET    projects/<id>/own-item-prices                itens do domínio do
                                                    projeto com o preço dele
PUT    projects/<id>/own-item-prices/<item_id>      {"price_date",
                                                    "adjustment_index_id",
                                                    "value" ou "productive_value"
                                                    e "unproductive_value",
                                                    "source"}
DELETE projects/<id>/own-item-prices/<item_id>      tira o preço

GET    own-items/<id>/structure      composição própria (passo 2): cabeçalho e
                                     itens, cada um marcado se é próprio
PUT    own-items/<id>/structure      {"production", "fic", "composition_group",
                                     "items": [{"input_group", "code",
                                     "description", "unit", "quantity",
                                     "input_use"}]}: troca os itens; recusa
                                     ciclo de auxiliares próprias

Escopos: leitura budgets:budgets:read; gravação budgets:budgets:update.
O item é do usuário ou da equipe; quem não o vê recebe 404.
"""

from __future__ import annotations

from django.db import IntegrityError
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.models import Project
from input_values.api.views import HasInputValueScope
from own_items import domain
from own_items import compositions
from own_items.models import OwnCompositionItem, OwnItem, OwnItemPrice
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication


def get_code_checker():
    """Consulta de códigos no pricebook-engine (trocada nos testes)."""
    from own_items.adapters import PricebookCodeAdapter

    return PricebookCodeAdapter()


def _text(value):
    return None if value is None else format(value, "f")


def item_data(item: OwnItem) -> dict:
    return {
        "id": item.pk,
        "kind": item.kind,
        "kind_label": item.get_kind_display(),
        "code": item.code,
        "description": item.description,
        "unit": item.unit,
        "unit_mass": _text(item.unit_mass),
        "active": item.active,
        "team_id": item.team_id,
        "owner_user_id": item.owner_user_id,
        "in_use": _in_use(item),
        "updated_at": item.updated_at,
    }


def price_data(price: OwnItemPrice | None) -> dict | None:
    if price is None:
        return None
    return {
        "price_date": price.price_date.isoformat(),
        "adjustment_index_id": price.adjustment_index_id,
        "value": _text(price.value),
        "productive_value": _text(price.productive_value),
        "unproductive_value": _text(price.unproductive_value),
        "source": price.source,
        "updated_at": price.updated_at,
    }


def _in_use(item: OwnItem) -> bool:
    """Tem preço em projeto ou é usado numa estrutura do orçamento, numa
    composição própria do domínio ou (composição) num serviço."""
    from app.models import BudgetComposition
    from input_values.models import BudgetCompositionStructureItem

    if item.prices.exists():
        return True
    projects = Project.objects.filter(domain.project_domain_q_for(item))
    if OwnCompositionItem.objects.filter(
        code=item.code, composition__in=OwnItem.objects.filter(domain.domain_q(item.team_id, item.owner_user_id))
    ).exists():
        return True
    if item.kind == OwnItem.Kind.COMPOSITION and BudgetComposition.objects.filter(
        composition_id=item.code, budget__project__in=projects
    ).exists():
        return True
    return BudgetCompositionStructureItem.objects.filter(
        code=item.code, structure__budget__project__in=projects
    ).exists()


def _error(field: str, message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({field: [message]}, status=code)


def _check_code(code: str, *, team_id, owner_user_id, exclude_pk=None) -> Response | None:
    problem = domain.code_problem(code)
    if problem:
        return _error("code", problem)
    same = OwnItem.objects.filter(domain.domain_q(team_id, owner_user_id), code=code)
    if exclude_pk:
        same = same.exclude(pk=exclude_pk)
    if same.exists():
        return _error("code", f"Já existe um item próprio com o código {code}.")
    try:
        exists = get_code_checker().exists(code)
    except PricebookError as exc:
        return Response(
            {"detail": f"Não foi possível conferir o código no SICRO: {exc}"},
            status=status.HTTP_502_BAD_GATEWAY,
        )
    if exists:
        return _error("code", f"O código {code} já existe no SICRO.")
    return None


class ItemSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=OwnItem.Kind.choices)
    code = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=250)
    unit = serializers.CharField(max_length=30)
    unit_mass = serializers.DecimalField(14, 6, min_value=0, required=False, allow_null=True, default=None)
    team_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    active = serializers.BooleanField(required=False, default=True)


class ItemUpdateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20, required=False)
    description = serializers.CharField(max_length=250, required=False)
    unit = serializers.CharField(max_length=30, required=False)
    unit_mass = serializers.DecimalField(14, 6, min_value=0, required=False, allow_null=True)
    active = serializers.BooleanField(required=False)


def _domain_of(request, team_id):
    """(team_id, owner_user_id) do item novo, ou a resposta de erro."""
    who = principal(request)
    if team_id is not None:
        if not who.superuser and team_id not in who.teams:
            return None, _error("team_id", "Você não participa desta equipe.")
        return (team_id, who.user_id), None
    if who.user_id is None:
        return None, _error("team_id", "Usuário sem identificação: informe a equipe.")
    return (None, who.user_id), None


def _visible(request):
    return OwnItem.objects.filter(domain.visible_q(principal(request)))


@api_view(["GET", "POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def own_items(request):
    if request.method == "GET":
        items = _visible(request)
        params = request.query_params
        if params.get("project_id"):
            project = Project.objects.filter(pk=params["project_id"]).first() if params["project_id"].isdigit() else None
            if project is None or not principal(request).sees(project):
                return Response({"detail": "Não encontrado."}, status=status.HTTP_404_NOT_FOUND)
            items = OwnItem.objects.filter(domain.project_domain_q(project))
        if params.get("team_id", "").isdigit():
            items = items.filter(team_id=int(params["team_id"]))
        elif params.get("team_id") == "none":
            items = items.filter(team_id__isnull=True)
        if params.get("kind"):
            items = items.filter(kind=params["kind"])
        if params.get("active") in ("true", "false"):
            items = items.filter(active=params["active"] == "true")
        if params.get("search"):
            term = params["search"].strip()
            from django.db.models import Q

            items = items.filter(Q(code__icontains=term) | Q(description__icontains=term))
        return Response({"results": [item_data(item) for item in items[:500]]})

    serializer = ItemSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    owner, error = _domain_of(request, data["team_id"])
    if error:
        return error
    team_id, owner_user_id = owner
    code = domain.normalize_code(data["code"]) or domain.next_code(
        data["kind"], list(OwnItem.objects.filter(domain.domain_q(team_id, owner_user_id)).values_list("code", flat=True))
    )
    error = _check_code(code, team_id=team_id, owner_user_id=owner_user_id)
    if error:
        return error
    item = OwnItem(
        kind=data["kind"],
        code=code,
        description=data["description"].strip(),
        unit=data["unit"].strip(),
        unit_mass=data["unit_mass"] if data["kind"] == OwnItem.Kind.MATERIAL else None,
        active=data["active"],
        team_id=team_id,
        owner_user_id=owner_user_id,
        created_by_user_id=principal(request).user_id,
        updated_by_user_id=principal(request).user_id,
    )
    try:
        item.save()
    except IntegrityError:
        return _error("code", f"Já existe um item próprio com o código {code}.")
    return Response(item_data(item), status=status.HTTP_201_CREATED)


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def own_item_next_code(request):
    kind = request.query_params.get("kind", "")
    if kind not in OwnItem.Kind.values:
        return _error("kind", "Informe kind: MA, EQ, MO ou CO.")
    raw = request.query_params.get("team_id", "")
    owner, error = _domain_of(request, int(raw) if raw.isdigit() else None)
    if error:
        return error
    codes = OwnItem.objects.filter(domain.domain_q(*owner)).values_list("code", flat=True)
    return Response({"kind": kind, "code": domain.next_code(kind, list(codes))})


@api_view(["GET", "PATCH", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def own_item_detail(request, own_item_id):
    item = get_object_or_404(_visible(request), pk=own_item_id)
    if request.method == "GET":
        return Response(item_data(item))
    if request.method == "DELETE":
        if _in_use(item):
            return Response(
                {"detail": f"{item.code} tem preço em projeto ou é usado em composição: inative-o."},
                status=status.HTTP_409_CONFLICT,
            )
        item.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = ItemUpdateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if "code" in data:
        code = domain.normalize_code(data["code"])
        if code != item.code:
            if _in_use(item):
                return _error("code", "O código não muda depois que o item tem preço ou uso em composição.")
            error = _check_code(code, team_id=item.team_id, owner_user_id=item.owner_user_id, exclude_pk=item.pk)
            if error:
                return error
            item.code = code
    for name in ("description", "unit"):
        if name in data:
            setattr(item, name, data[name].strip())
    if "unit_mass" in data and item.kind == OwnItem.Kind.MATERIAL:
        item.unit_mass = data["unit_mass"]
    if "active" in data:
        item.active = data["active"]
    item.updated_by_user_id = principal(request).user_id
    item.save()
    return Response(item_data(item))


class PriceSerializer(serializers.Serializer):
    price_date = serializers.DateField()
    adjustment_index_id = serializers.IntegerField(required=False, allow_null=True, default=None, min_value=1)
    value = serializers.DecimalField(20, 4, min_value=0, required=False, allow_null=True, default=None)
    productive_value = serializers.DecimalField(20, 4, min_value=0, required=False, allow_null=True, default=None)
    unproductive_value = serializers.DecimalField(20, 4, min_value=0, required=False, allow_null=True, default=None)
    source = serializers.CharField(required=False, allow_blank=True, default="")


def _project_items(project):
    """Insumos próprios do projeto: a composição não tem preço, o custo dela
    sai dos itens."""
    return OwnItem.objects.filter(domain.project_domain_q(project)).exclude(kind=OwnItem.Kind.COMPOSITION)


@api_view(["GET"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def project_own_item_prices(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    prices = {price.item_id: price for price in project.own_item_prices.all()}
    items = [item for item in _project_items(project) if item.active or item.pk in prices]
    return Response(
        {
            "project_id": project.pk,
            "team_id": project.team_id,
            "items": [{**item_data(item), "price": price_data(prices.get(item.pk))} for item in items],
        }
    )


@api_view(["PUT", "DELETE"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def project_own_item_price(request, project_id, own_item_id):
    project = get_object_or_404(Project, pk=project_id)
    item = get_object_or_404(_project_items(project), pk=own_item_id)
    price = project.own_item_prices.filter(item=item).first()
    if request.method == "DELETE":
        if price is not None:
            price.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    serializer = PriceSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if item.kind == OwnItem.Kind.EQUIPMENT:
        if data["productive_value"] is None or data["unproductive_value"] is None:
            return _error("productive_value", "Equipamento: informe o custo horário produtivo e o improdutivo.")
        data["value"] = None
    else:
        if data["value"] is None:
            return _error("value", "Informe o preço.")
        data["productive_value"] = data["unproductive_value"] = None
    created = price is None
    price = price or OwnItemPrice(project=project, item=item)
    for name, value in data.items():
        setattr(price, name, value)
    price.updated_by_user_id = principal(request).user_id
    price.save()
    return Response(
        {**item_data(item), "price": price_data(price)},
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


class CompositionItemSerializer(serializers.Serializer):
    input_group = serializers.ChoiceField(choices=OwnCompositionItem.GROUPS)
    code = serializers.CharField(max_length=20)
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    unit = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    quantity = serializers.DecimalField(20, 7, min_value=0)
    input_use = serializers.DecimalField(9, 6, min_value=0, max_value=1, required=False, allow_null=True)
    proprietary_item = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["input_group"] != "EQ":
            attrs["input_use"] = None
        elif attrs.get("input_use") is None:
            raise serializers.ValidationError({"input_use": "Equipamento: informe a utilização produtiva (0 a 1)."})
        attrs["code"] = domain.normalize_code(attrs["code"])
        return attrs


class CompositionSerializer(serializers.Serializer):
    production = serializers.DecimalField(20, 7, min_value=0)
    fic = serializers.DecimalField(20, 7, min_value=0, required=False, default=0)
    composition_group = serializers.CharField(max_length=10, required=False, allow_blank=True, default="")
    items = CompositionItemSerializer(many=True)

    def validate_production(self, value):
        if value <= 0:
            raise serializers.ValidationError("A produção precisa ser maior que zero.")
        return value

    def validate_items(self, value):
        if len(value) > 500:
            raise serializers.ValidationError("No máximo 500 itens.")
        return value


def _structure_data(item: OwnItem) -> dict:
    own = {
        other.code: other
        for other in OwnItem.objects.filter(domain.domain_q(item.team_id, item.owner_user_id))
    }
    return {
        **item_data(item),
        "production": _text(item.production),
        "fic": _text(item.fic),
        "composition_group": item.composition_group,
        "items": [
            {
                "input_group": row.input_group,
                "code": row.code,
                "description": row.description,
                "unit": row.unit,
                "quantity": _text(row.quantity),
                "input_use": _text(row.input_use),
                "proprietary_item": row.proprietary_item,
                "own": row.code in own,
            }
            for row in item.composition_items.all()
        ],
    }


@api_view(["GET", "PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasInputValueScope])
def own_item_structure(request, own_item_id):
    item = get_object_or_404(_visible(request).filter(kind=OwnItem.Kind.COMPOSITION), pk=own_item_id)
    if request.method == "GET":
        return Response(_structure_data(item))

    serializer = CompositionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    rows = data["items"]
    same_domain = {
        other.code: other
        for other in OwnItem.objects.filter(domain.domain_q(item.team_id, item.owner_user_id)).prefetch_related(
            "composition_items"
        )
    }
    problems = compositions.item_problems(rows, same_domain)
    if any(row["code"] == item.code for row in rows):
        problems.insert(0, f"{item.code} não pode ser auxiliar de si mesma.")
    if problems:
        return Response({"items": problems}, status=status.HTTP_400_BAD_REQUEST)
    composition_map = {code: other for code, other in same_domain.items() if other.kind == OwnItem.Kind.COMPOSITION}
    path = compositions.cycle_path(
        item.code, [row["code"] for row in rows if row["input_group"] == "AX"], composition_map
    )
    if path:
        return Response(
            {"items": [f"Ciclo de auxiliares: {' → '.join(path)}."]}, status=status.HTTP_400_BAD_REQUEST
        )
    # Descrição e unidade dos itens próprios vêm do cadastro.
    for row in rows:
        own = same_domain.get(row["code"])
        if own is not None:
            row["description"], row["unit"] = own.description, own.unit
    item.production = data["production"]
    item.fic = data["fic"]
    item.composition_group = data["composition_group"].strip()
    item.updated_by_user_id = principal(request).user_id
    item.save()
    compositions.replace_items(item, rows)
    item.refresh_from_db()
    return Response(_structure_data(item))
