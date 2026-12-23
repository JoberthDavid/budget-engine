"""Composições próprias a partir dos materiais asfálticos.

Na tela dos materiais asfálticos, o usuário escolhe um material da tela e
o tipo da composição; cada uma é principal e entra num serviço do
orçamento (existente ou novo) com o fator e o BDI informados:

- "Aquisição de <descrição do material>" (unidade do material, produção
  1): o material do SICRO (1 unidade). Vale o preço do SICRO ou o da
  substituição do orçamento (ANP + ICMS, Cotações);
- "Transporte de <descrição do material>" (t, produção 1): uma linha AX
  por via com a composição de transporte do SICRO (R$/t·km) e quantidade
  = km da origem adotada para o produto da ANP vinculado ao material. O composition-engine chega ao mesmo frete da
  tela (Σ km × custo do transporte), sem ICMS e sem BDI.

Os nomes são sempre esses. Criar de novo para o mesmo material e tipo
atualiza a composição (nome e, no transporte, origem e km do momento).
Na soma dos planos de trabalho, a quantidade do serviço vem dos planos.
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
    item: OwnItem
    kind: str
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


def _why_no_freight(linked) -> str:
    reasons = sorted({item.error for item in linked.result.origins if item.error})
    detail = f" ({reasons[0]})" if reasons else ""
    return (
        f"{linked.material.code}: nenhuma origem com transporte calculado{detail}. "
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


ACQUISITION = "ACQUISITION"
TRANSPORT = "TRANSPORT"
KINDS = (ACQUISITION, TRANSPORT)


def composition_name(kind: str, material) -> str:
    prefix = "Aquisição de " if kind == ACQUISITION else "Transporte de "
    return (prefix + material.description)[:250]


def _acquisition_rows(material) -> list[dict]:
    return [
        {
            "input_group": "MA",
            "code": material.code,
            "description": material.description[:500],
            "unit": material.unit,
            "quantity": Decimal(1),
            "input_use": None,
            "proprietary_item": "",
        }
    ]


def _refresh(item: OwnItem, name: str, unit: str, user_id) -> None:
    item.description = name
    item.unit = unit
    item.production = Decimal(1)
    item.updated_by_user_id = user_id
    item.save()


def create(
    budget: Budget,
    material_code: str,
    *,
    kind: str,
    service: BudgetService | None,
    new_service: dict | None,
    factor: Decimal,
    budget_bdi_id: int,
    user_id: int | None,
) -> Created:
    """Monta (ou atualiza) a composição do tipo e a põe no serviço."""
    if kind not in KINDS:
        raise AsphaltCompositionError(f"Tipo de composição inválido: {kind}.")
    report = build_report(budget)
    linked = next((item for item in report.materials if item.material.code == material_code), None)
    if linked is None:
        raise AsphaltCompositionError(
            f"{material_code} não está vinculado a um produto da ANP neste orçamento (Vínculo SICRO → ANP)."
        )
    material = linked.material
    origin = None
    if kind == TRANSPORT:
        origin = _origin_with_freight(linked.result)
        if origin is None:
            raise AsphaltCompositionError(_why_no_freight(linked), conflict=True)

    warnings: list[str] = []
    if kind == ACQUISITION and not budget.input_substitutions.filter(group="MA", sicro_code=material.code).exists():
        warnings.append(
            f"{material.code} está com o preço do SICRO na composição: use \"Substituir\" para o preço "
            "calculado (ANP + ICMS)."
        )

    name = composition_name(kind, material)
    unit = material.unit if kind == ACQUISITION else "t"
    with transaction.atomic():
        record = AsphaltComposition.objects.select_for_update().filter(
            budget=budget, material_code=material.code
        ).first()
        if record is None:
            record = AsphaltComposition(budget=budget, material_code=material.code)
        field_name = "acquisition" if kind == ACQUISITION else "transport"
        item = getattr(record, field_name)
        if item is None:
            item = _new_item(budget.project, OwnItem.Kind.COMPOSITION, name, unit, user_id)
            setattr(record, field_name, item)
        else:
            _refresh(item, name, unit, user_id)
        if kind == ACQUISITION:
            own_compositions.replace_items(item, _acquisition_rows(material))
        else:
            own_compositions.replace_items(item, _auxiliary_rows(origin))
            record.origin_id = origin.origin.id
            record.origin_name = origin.origin.name[:200]
        record.save()

        if new_service is not None:
            service = BudgetService.objects.create(
                budget=budget, **{**new_service, "code": new_service.get("code") or item.code}
            )
        budget_composition = None
        if service is not None:
            budget_composition = service.compositions.filter(composition_id=item.code).first()
            if budget_composition is None:
                existing = budget.compositions.filter(composition_id=item.code).first()
                budget_composition = BudgetComposition.objects.create(
                    budget=budget,
                    service=service,
                    composition_id=item.code,
                    unit=item.unit,
                    reference_base_date=(
                        existing.reference_base_date if existing else transport_reference(budget)
                    ),
                    factor=factor,
                    budget_bdi_id=budget_bdi_id,
                )
            else:
                budget_composition.factor = factor
                budget_composition.unit = item.unit
                budget_composition.budget_bdi_id = budget_bdi_id
                budget_composition.save(update_fields=["factor", "unit", "budget_bdi"])
    return Created(
        record=record, item=item, kind=kind, budget_composition=budget_composition, service=service,
        warnings=warnings,
    )
