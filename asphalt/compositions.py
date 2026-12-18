"""Composições próprias a partir dos materiais asfálticos.

Na tela dos materiais asfálticos, por material:

- auxiliar "Transporte de <material>" (unidade t, produção 1): uma linha
  AX por via com a composição de transporte do SICRO (R$/t·km) e
  quantidade = km da origem adotada. O composition-engine chega ao mesmo
  frete da tela (Σ km × custo do transporte), sem ICMS e sem BDI;
- principal "Fornecimento e transporte de <material>" (unidade do
  material, produção 1): o material do SICRO (1 unidade) + a auxiliar
  (t por unidade). O material vale pelo preço do SICRO ou pela
  substituição do orçamento (ANP + ICMS, Cotações);
- a principal entra num serviço do orçamento (existente ou novo) com o
  fator e o BDI informados. Na soma dos planos de trabalho, a quantidade
  do serviço vem dos planos.

Criar de novo para o mesmo material atualiza a auxiliar (origem e km do
momento) e reaproveita a principal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction

from app.models import Budget, BudgetComposition, BudgetService
from asphalt.application import build_report, transport_reference
from asphalt.domain import VIA_NAMES
from asphalt.models import AsphaltComposition
from own_items import compositions as own_compositions
from own_items import domain as own_domain
from own_items.models import OwnItem

QUANTITY = Decimal("0.0000001")


class AsphaltCompositionError(Exception):
    def __init__(self, message: str, conflict: bool = False):
        super().__init__(message)
        self.message = message
        self.conflict = conflict


@dataclass
class Created:
    record: AsphaltComposition
    budget_composition: BudgetComposition | None
    service: BudgetService | None
    warnings: list[str] = field(default_factory=list)


def _origin_with_freight(result):
    """A origem adotada; sem ela, a de menor frete entre as que têm rota."""
    if result.adopted is not None and result.adopted.freight_lines:
        return result.adopted
    with_freight = [item for item in result.origins if item.freight_lines and item.freight is not None]
    if not with_freight:
        return None
    return min(with_freight, key=lambda item: (item.freight, item.origin.id))


def _mass(material, origin) -> Decimal:
    """t por unidade do material: 1 para o material em t; senão a do frete."""
    if material.unit.strip().lower() == "t":
        return Decimal(1)
    total = sum((line.cost for line in origin.freight_lines), Decimal(0))
    if not total:
        return Decimal(1)
    return (origin.freight / total).quantize(QUANTITY)


def _why_no_freight(result) -> str:
    reasons = sorted({item.error for item in result.origins if item.error})
    detail = f" ({reasons[0]})" if reasons else ""
    return (
        f"{result.material.code}: nenhuma origem com transporte calculado{detail}. "
        "O transporte precisa do preço da ANP, do ICMS, do BDI dos materiais asfálticos e dos km da rota."
    )


def _new_item(project, kind, description, unit, user_id) -> OwnItem:
    codes = OwnItem.objects.filter(own_domain.project_domain_q(project)).values_list("code", flat=True)
    return OwnItem.objects.create(
        kind=kind,
        code=own_domain.next_code(kind, list(codes)),
        description=description[:250],
        unit=unit,
        team_id=project.team_id,
        owner_user_id=project.owner_user_id,
        production=Decimal(1),
        created_by_user_id=user_id,
        updated_by_user_id=user_id,
    )


def _auxiliary_rows(origin, mass_unit="t") -> list[dict]:
    return [
        {
            "input_group": "AX",
            "code": line.transport_code,
            "description": f"{line.transport_description} ({VIA_NAMES[line.via]})"[:500],
            "unit": "tkm",
            "quantity": line.km.quantize(QUANTITY),
            "input_use": None,
            "proprietary_item": "",
        }
        for line in origin.freight_lines
    ]


def _main_rows(material, auxiliary: OwnItem, mass: Decimal) -> list[dict]:
    return [
        {
            "input_group": "MA",
            "code": material.code,
            "description": material.description[:500],
            "unit": material.unit,
            "quantity": Decimal(1),
            "input_use": None,
            "proprietary_item": "",
        },
        {
            "input_group": "AX",
            "code": auxiliary.code,
            "description": auxiliary.description,
            "unit": auxiliary.unit,
            "quantity": mass,
            "input_use": None,
            "proprietary_item": "",
        },
    ]


def create(
    budget: Budget,
    material_code: str,
    *,
    service: BudgetService | None,
    new_service: dict | None,
    factor: Decimal,
    budget_bdi_id: int,
    user_id: int | None,
) -> Created:
    """Monta (ou atualiza) a auxiliar e a principal e põe a principal no serviço."""
    report = build_report(budget)
    result = next((item for item in report.materials if item.material.code == material_code), None)
    if result is None:
        raise AsphaltCompositionError(f"{material_code} não é um material asfáltico com preço da ANP.")
    origin = _origin_with_freight(result)
    if origin is None:
        raise AsphaltCompositionError(_why_no_freight(result), conflict=True)

    material = result.material
    project = budget.project
    mass = _mass(material, origin)
    warnings: list[str] = []
    if not budget.input_substitutions.filter(group="MA", sicro_code=material.code).exists():
        warnings.append(
            f"{material.code} está com o preço do SICRO na composição: use \"Substituir\" para o preço "
            "calculado (ANP + ICMS)."
        )

    with transaction.atomic():
        record = AsphaltComposition.objects.select_for_update().filter(
            budget=budget, material_code=material.code
        ).first()
        auxiliary_name = f"Transporte de {material.description} - origem {origin.origin.name}"
        if record is None:
            auxiliary = _new_item(project, OwnItem.Kind.COMPOSITION, auxiliary_name, "t", user_id)
            main = _new_item(
                project, OwnItem.Kind.COMPOSITION, f"Fornecimento e transporte de {material.description}",
                material.unit, user_id,
            )
            record = AsphaltComposition(budget=budget, material_code=material.code, auxiliary=auxiliary, main=main)
        else:
            auxiliary, main = record.auxiliary, record.main
            auxiliary.description = auxiliary_name[:250]
            auxiliary.production = Decimal(1)
            auxiliary.updated_by_user_id = user_id
            auxiliary.save()
        own_compositions.replace_items(auxiliary, _auxiliary_rows(origin))
        own_compositions.replace_items(main, _main_rows(material, auxiliary, mass))
        record.origin_id = origin.origin.id
        record.origin_name = origin.origin.name[:200]
        record.save()

        if new_service is not None:
            service = BudgetService.objects.create(
                budget=budget, **{**new_service, "code": new_service.get("code") or main.code}
            )
        budget_composition = None
        if service is not None:
            budget_composition = service.compositions.filter(composition_id=main.code).first()
            if budget_composition is None:
                existing = budget.compositions.filter(composition_id=main.code).first()
                budget_composition = BudgetComposition.objects.create(
                    budget=budget,
                    service=service,
                    composition_id=main.code,
                    reference_base_date=(
                        existing.reference_base_date if existing else transport_reference(budget)
                    ),
                    factor=factor,
                    budget_bdi_id=budget_bdi_id,
                )
            else:
                budget_composition.factor = factor
                budget_composition.budget_bdi_id = budget_bdi_id
                budget_composition.save(update_fields=["factor", "budget_bdi"])
    return Created(record=record, budget_composition=budget_composition, service=service, warnings=warnings)
