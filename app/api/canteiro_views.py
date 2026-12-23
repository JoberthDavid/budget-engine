"""Quantitativos físicos do canteiro, sem valores monetários."""
from decimal import Decimal

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from app.api.budget_permissions import HasBudgetCanteiroScope
from app.models import Budget, Canteiro, CanteiroInstallation
from quotations.domain.sicro import PricebookError
from security.authentication import ManifoldJWTAuthentication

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

    def validate_installations(self, rows):
        seen = set()
        for row in rows:
            if row["catalog_installation_id"] in seen:
                raise serializers.ValidationError(
                    f"Instalação {row['catalog_installation_id']} repetida no canteiro."
                )
            seen.add(row["catalog_installation_id"])
        return rows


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
        "duration_months": canteiro.duration_months,
        "covered_land_ratio": canteiro.covered_land_ratio,
        "feat": canteiro.feat,
        "k2": canteiro.k2,
        "covered_area_m2": canteiro.covered_area_m2,
        "land_area_m2": canteiro.land_area_m2,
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
        canteiro.save()
        canteiro.installations.all().delete()
        CanteiroInstallation.objects.bulk_create(rows)

    return Response(_payload(canteiro))
