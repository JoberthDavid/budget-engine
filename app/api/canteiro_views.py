"""Quantitativos físicos do canteiro, sem valores monetários."""
import logging
from decimal import Decimal

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import HasBudgetCanteiroScope
from app.site import site_payload
from app.models import Budget, Canteiro, CanteiroComposition, CanteiroInstallation
from quotations.domain.sicro import PricebookError
from security.access import principal
from security.authentication import ManifoldJWTAuthentication

logger = logging.getLogger(__name__)

FINALIZED_DETAIL = "Orçamento finalizado não pode ser alterado."


def get_canteiro_catalog():
    """Porta do catálogo de instalações do pricebook (trocada nos testes)."""
    from app.adapters.pricebook_canteiro import PricebookCanteiroCatalogAdapter

    return PricebookCanteiroCatalogAdapter()


class CanteiroInstallationInputSerializer(serializers.Serializer):
    """Do cliente valem só o id do catálogo e a quantidade.

    Código, nome, contêiner, área unitária e posição vêm do catálogo do
    pricebook-engine na gravação; os campos enviados são aceitos (a tela
    manda a linha inteira) e ignorados.
    """

    catalog_installation_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=0, max_value=32767)


class CanteiroInputSerializer(serializers.Serializer):
    manual_segment_length_km = serializers.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal("0.001"),
        required=False, allow_null=True,
    )
    installations = CanteiroInstallationInputSerializer(many=True)
    cmcc = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False, allow_null=True,
    )
    cmcc_source = serializers.CharField(max_length=200, required=False, allow_blank=True)
    container_life_months = serializers.IntegerField(min_value=1, max_value=600, required=False)
    manual_cp = serializers.DecimalField(
        max_digits=8, decimal_places=4, min_value=Decimal("0.0001"), required=False, allow_null=True,
    )
    # Ponto do canteiro de obras (o mesmo dos asfálticos e do NER, app.site).
    site_latitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal("-90"), max_value=Decimal("90"),
        required=False, allow_null=True,
    )
    site_longitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal("-180"), max_value=Decimal("180"),
        required=False, allow_null=True,
    )

    def validate(self, attrs):
        if ("site_latitude" in attrs) != ("site_longitude" in attrs) or (
            "site_latitude" in attrs and (attrs["site_latitude"] is None) != (attrs["site_longitude"] is None)
        ):
            raise serializers.ValidationError({"site_latitude": ["Informe latitude e longitude juntas."]})
        return attrs

    def validate_installations(self, rows):
        seen = set()
        for row in rows:
            if row["catalog_installation_id"] in seen:
                raise serializers.ValidationError(
                    f"Instalação {row['catalog_installation_id']} repetida no canteiro."
                )
            seen.add(row["catalog_installation_id"])
        return rows


def _composition_payload(canteiro):
    from app.canteiro_composition import problems

    record = (
        CanteiroComposition.objects.filter(budget_id=canteiro.budget_id)
        .select_related("main", "service").first()
    )
    return {
        "id": record.main_id if record else None,
        "code": record.main.code if record else None,
        "description": record.main.description if record else None,
        "service_code": record.service.code if record and record.service else None,
        "missing": problems(canteiro),
    }


def _payload(canteiro):
    return {
        "id": canteiro.pk,
        "budget_id": canteiro.budget_id,
        "budget_status": canteiro.budget.status,
        "quantity_source": canteiro.budget.quantity_source,
        "nature": canteiro.nature,
        "segment_length_km": canteiro.segment_length_km,
        "segment_length_source": canteiro.segment_length_source,
        "manual_segment_length_km": canteiro.manual_segment_length_km,
        "cp": canteiro.cp,
        "cp_source": canteiro.cp_source,
        "manual_cp": canteiro.manual_cp,
        "duration_months": canteiro.duration_months,
        "covered_land_ratio": canteiro.covered_land_ratio,
        "feat": canteiro.feat,
        "k2": canteiro.k2,
        "covered_area_m2": canteiro.covered_area_m2,
        "land_area_m2": canteiro.land_area_m2,
        "container_life_months": canteiro.container_life_months,
        "cmcc": canteiro.cmcc,
        "cmcc_source": canteiro.cmcc_source,
        # Texto, como nas outras telas: o ponto do canteiro de obras (app.site).
        "site_latitude": site_payload(canteiro.budget)["latitude"],
        "site_longitude": site_payload(canteiro.budget)["longitude"],
        "composition": _composition_payload(canteiro),
        "installations": [
            {
                "id": row.pk,
                "catalog_installation_id": row.catalog_installation_id,
                "installation_code": row.installation_code,
                "installation_name": row.installation_name,
                "container_code": row.container_code,
                "container_description": row.container_description,
                "unit_area_m2": row.unit_area_m2,
                "quantity": row.quantity,
                "total_area_m2": row.total_area_m2,
                "position": row.position,
            }
            for row in canteiro.installations.all()
        ],
    }


def _installation_rows(canteiro, catalog, items):
    """Linhas a gravar, com os dados do catálogo; e os ids desconhecidos.

    Instalação que saiu do catálogo (inativada no pricebook) mas já estava
    gravada no canteiro mantém os dados gravados: só a quantidade muda.
    Zerada, deixa de ser gravada. Id que nunca esteve no catálogo nem no
    canteiro é recusado.
    """
    saved = {row.catalog_installation_id: row for row in canteiro.installations.all()}
    rows, unknown = [], []
    for item in items:
        pk, quantity = item["catalog_installation_id"], item["quantity"]
        reference = catalog.get(pk)
        if reference is not None:
            rows.append(CanteiroInstallation(
                canteiro=canteiro,
                catalog_installation_id=pk,
                installation_code=reference.code,
                installation_name=reference.name,
                container_code=reference.container_code,
                container_description=reference.container_description,
                unit_area_m2=reference.unit_area_m2,
                quantity=quantity,
                position=reference.position,
            ))
        elif pk in saved:
            if quantity:
                old = saved[pk]
                rows.append(CanteiroInstallation(
                    canteiro=canteiro,
                    catalog_installation_id=pk,
                    installation_code=old.installation_code,
                    installation_name=old.installation_name,
                    container_code=old.container_code,
                    container_description=old.container_description,
                    unit_area_m2=old.unit_area_m2,
                    quantity=quantity,
                    position=old.position,
                ))
        else:
            unknown.append(pk)
    return rows, unknown


@api_view(["GET", "PUT"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetCanteiroScope])
def budget_canteiro(request, budget_id):
    budget = get_object_or_404(Budget, pk=budget_id)
    canteiro, _ = Canteiro.objects.get_or_create(budget=budget)
    canteiro.budget = budget

    if request.method == "GET":
        return Response(_payload(canteiro))

    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)

    serializer = CanteiroInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    # Se o orçamento já tem extensão explícita por SNV, ela prevalece.
    domain_has_extent = budget.budget_domains.filter(
        initial_km__isnull=False, final_km__isnull=False,
    ).exists()
    manual_length = None if domain_has_extent else data.get("manual_segment_length_km")

    try:
        catalog = get_canteiro_catalog().installations(canteiro.nature)
    except PricebookError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

    rows, unknown = _installation_rows(canteiro, catalog, data["installations"])
    if unknown:
        return Response(
            {"installations": [
                "Instalação fora do catálogo de referência do canteiro: "
                + ", ".join(str(pk) for pk in unknown) + "."
            ]},
            status=status.HTTP_400_BAD_REQUEST,
        )

    with transaction.atomic():
        canteiro.manual_segment_length_km = manual_length
        for name in ("cmcc", "cmcc_source", "container_life_months", "manual_cp"):
            if name in data:
                setattr(canteiro, name, data[name])
        canteiro.save()
        canteiro.installations.all().delete()
        CanteiroInstallation.objects.bulk_create(rows)
        messages = []
        if "site_latitude" in data:
            from app.site import set_site_point

            messages = set_site_point(budget, data["site_latitude"], data["site_longitude"]).messages

    payload = _payload(canteiro)
    if messages:
        payload["site_messages"] = messages
    return Response(payload)


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasBudgetCanteiroScope])
def budget_canteiro_composition(request, budget_id):
    """Cria ou atualiza a composição do canteiro (Equação 16)."""
    from app.canteiro_composition import CanteiroCompositionError, create

    budget = get_object_or_404(Budget, pk=budget_id)
    if budget.status == Budget.Status.FINALIZED:
        return Response({"detail": FINALIZED_DETAIL}, status=status.HTTP_409_CONFLICT)
    canteiro, _ = Canteiro.objects.get_or_create(budget=budget)
    try:
        result = create(budget, user_id=principal(request).user_id)
    except CanteiroCompositionError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:  # o motivo vai para a tela e o traceback para o log
        logger.exception("Falha ao criar a composição do canteiro do orçamento %s", budget.pk)
        return Response(
            {"detail": f"Não foi possível criar a composição do canteiro ({type(exc).__name__}: {exc})."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    payload = _payload(canteiro)
    payload["composition"].update({"created": result.created, "messages": result.messages})
    return Response(payload, status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK)
