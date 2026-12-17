from django.db import transaction

from occurrences.models import (
    Material,
    SupplierLocationMaterial,
    SupplierLocationMaterialNature,
)
from quotations.adapters.pricebook_prices import PricebookMaterialPriceAdapter


class UnknownMaterialCodes(Exception):
    """Códigos que o SICRO não conhece (vira erro 400 no campo)."""

    def __init__(self, codes):
        super().__init__(", ".join(codes))
        self.codes = codes


def get_sicro_prices():
    """Porta dos preços SICRO (trocada nos testes)."""
    return PricebookMaterialPriceAdapter()


def materials_from_codes(codes):
    """
    Material de cada código SICRO, com a descrição e a unidade do
    pricebook-engine (mesma regra da cotação). Devolve os ids na ordem
    dos códigos; código desconhecido levanta UnknownMaterialCodes e falha
    do pricebook levanta PricebookError.
    """
    port = get_sicro_prices()
    ids = []
    unknown = []
    for code in codes:
        sicro = port.latest(code)
        if sicro is None:
            unknown.append(code)
            continue
        material, _ = Material.objects.update_or_create(
            code=code,
            defaults={
                "description": sicro.description or code,
                "unit": sicro.unit,
                "active": True,
            },
        )
        ids.append(material.pk)
    if unknown:
        raise UnknownMaterialCodes(unknown)
    return ids


@transaction.atomic
def save_supplier_location(serializer, *, replace=False):
    """
    Persiste uma unidade fornecedora e sincroniza suas relações.

    Args:
        serializer: SupplierLocationSerializer validado.
        replace: Quando True, aplica semântica de substituição (PUT).
                 Quando False, preserva relações omitidas (PATCH).

    Returns:
        SupplierLocation persistida.
    """
    validated_data = serializer.validated_data

    nature_ids = validated_data.pop("nature_ids", None)
    material_ids = validated_data.pop("material_ids", None)
    material_codes = validated_data.pop("material_codes", None)

    if material_codes is not None:
        # Materiais escolhidos pelo código SICRO somam-se aos por id.
        from_codes = materials_from_codes(material_codes)
        material_ids = list(dict.fromkeys([*(material_ids or []), *from_codes]))

    location = serializer.save()

    if nature_ids is not None:
        sync_location_natures(location, nature_ids)

    elif replace:
        sync_location_natures(location, [])

    if material_ids is not None:
        sync_location_materials(location, material_ids)

    elif replace:
        sync_location_materials(location, [])

    return location


def sync_location_natures(location, nature_ids):
    """
    Substitui integralmente as naturezas associadas à unidade.
    """
    SupplierLocationMaterialNature.objects.filter(
        supplier_location=location,
    ).exclude(
        material_nature_id__in=nature_ids,
    ).delete()

    existing_ids = set(
        SupplierLocationMaterialNature.objects.filter(
            supplier_location=location,
            material_nature_id__in=nature_ids,
        ).values_list("material_nature_id", flat=True)
    )

    new_links = [
        SupplierLocationMaterialNature(
            supplier_location=location,
            material_nature_id=nature_id,
        )
        for nature_id in nature_ids
        if nature_id not in existing_ids
    ]

    if new_links:
        SupplierLocationMaterialNature.objects.bulk_create(new_links)


def sync_location_materials(location, material_ids):
    """
    Sincroniza materiais por ativação e desativação lógica.
    """
    SupplierLocationMaterial.objects.filter(
        supplier_location=location,
    ).exclude(
        material_id__in=material_ids,
    ).update(active=False)

    existing_links = {
        link.material_id: link
        for link in SupplierLocationMaterial.objects.filter(
            supplier_location=location,
            material_id__in=material_ids,
        )
    }

    new_links = []

    for material_id in material_ids:
        link = existing_links.get(material_id)

        if link:
            if not link.active:
                link.active = True
                link.save(update_fields=["active"])
        else:
            new_links.append(
                SupplierLocationMaterial(
                    supplier_location=location,
                    material_id=material_id,
                    active=True,
                )
            )

    if new_links:
        SupplierLocationMaterial.objects.bulk_create(new_links)