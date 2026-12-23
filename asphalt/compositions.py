"""Composições próprias a partir dos materiais asfálticos.

Na tela dos materiais asfálticos, o usuário escolhe um material da tela e
o tipo da composição; cada uma é principal e entra num serviço do
orçamento (existente ou novo) com o fator e o BDI informados:

- "Aquisição de <descrição da ANP do produto vinculado>" (unidade do material, produção
  1): o material do SICRO (1 unidade), substituído no orçamento pelo preço
  calculado (ANP + ICMS + PIS + COFINS, Cotações): a criação faz a
  substituição, se ainda não houver; com valor em Valores de insumo, vale ele;
- "Transporte de <descrição da ANP do produto vinculado>" (t, produção 1): o frete da
  Portaria DNIT 1977/2017 da origem adotada, como um insumo próprio
  (material, t, quantidade 1) cujo preço é recalculado a cada cálculo do
  orçamento: equação tarifária × reajuste de Pavimentação + pedágio, com
  ICMS "por dentro" e sem BDI (a composição aplica o BDI dela).

Os nomes são sempre esses. Criar de novo para o mesmo material e tipo
atualiza a composição (nome e, no transporte, origem e km do momento).
Na soma dos planos de trabalho, a quantidade do serviço vem dos planos.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction

from app.models import Budget, BudgetComposition, BudgetService
from asphalt.application import build_report, freight_origin, transport_reference
from asphalt.domain import PORTARIA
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


def _why_no_freight(linked) -> str:
    reasons = sorted({item.error for item in linked.result.origins if item.error})
    detail = f" ({reasons[0]})" if reasons else ""
    return (
        f"{linked.material.code}: nenhuma origem com transporte calculado{detail}. "
        "O transporte precisa do preço da ANP, do ICMS, do BDI dos materiais asfálticos, dos km da rota e do "
        "índice de Pavimentação."
    )


def freight_description(linked) -> str:
    """Nome do insumo de frete: a descrição da ANP, sem origem e km, que
    mudam com a adoção."""
    return f"Frete de {linked.product.name} (ANP) - {PORTARIA}"[:250]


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


def _freight_rows(item: OwnItem) -> list[dict]:
    return [
        {
            "input_group": "MA",
            "code": item.code,
            "description": item.description[:500],
            "unit": "t",
            "quantity": Decimal(1),
            "input_use": None,
            "proprietary_item": "",
        }
    ]


ACQUISITION = "ACQUISITION"
TRANSPORT = "TRANSPORT"
KINDS = (ACQUISITION, TRANSPORT)


def composition_name(kind: str, product_name: str) -> str:
    """"Aquisição de " ou "Transporte de " + a descrição da ANP do produto
    vinculado ao material."""
    prefix = "Aquisição de " if kind == ACQUISITION else "Transporte de "
    return (prefix + product_name)[:250]


def material_description(linked) -> str:
    """O material do SICRO na aquisição, com a descrição da ANP."""
    return f"{linked.product.name} (ANP) - SICRO {linked.material.code}"


def _acquisition_rows(linked) -> list[dict]:
    material = linked.material
    return [
        {
            "input_group": "MA",
            "code": material.code,
            "description": material_description(linked)[:500],
            "unit": material.unit,
            "quantity": Decimal(1),
            "input_use": None,
            "proprietary_item": "",
        }
    ]


def _substitute(budget: Budget, linked, user_id) -> str | None:
    """Põe o preço calculado (ANP + ICMS + PIS + COFINS) no lugar do
    material do SICRO no orçamento, como o botão "Substituir": a composição
    de aquisição não depende do preço do SICRO (que nem sempre existe na UF e
    na data-base). Devolve o aviso quando não substitui."""
    from anp.application import substitution_description
    from input_values.api.substitution_views import _next_code
    from input_values.models import BudgetInputSubstitution, BudgetInputValue

    material = linked.material
    current = budget.input_substitutions.filter(group="MA", sicro_code=material.code).first()
    if current is not None:
        if current.source != BudgetInputSubstitution.Source.ASPHALT:
            return (f"{material.code} está substituído por uma cotação ({current.code}) em Cotações: "
                    "vale a cotação, não o preço calculado.")
        return None
    if budget.input_values.filter(code=material.code).exclude(source=BudgetInputValue.Source.FINALIZATION).exists():
        return (f"{material.code} tem valor em Valores de insumo: vale ele, não o preço calculado "
                "(apague-o para usar ANP + ICMS + PIS + COFINS).")
    BudgetInputSubstitution.objects.create(
        budget=budget,
        group="MA",
        source=BudgetInputSubstitution.Source.ASPHALT,
        sicro_code=material.code,
        sicro_description=material.description[:500],
        sicro_unit=(material.unit or "")[:30],
        code=_next_code(budget, "MA"),
        description=substitution_description(linked.product.name),
        updated_by_user_id=user_id,
    )
    return None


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
        origin = freight_origin(linked.result)
        if origin is None:
            raise AsphaltCompositionError(_why_no_freight(linked), conflict=True)

    warnings: list[str] = []

    name = composition_name(kind, linked.product.name)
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
            own_compositions.replace_items(item, _acquisition_rows(linked))
            warning = _substitute(budget, linked, user_id)
            if warning:
                warnings.append(warning)
        else:
            freight_name = freight_description(linked)
            freight = record.freight_item
            if freight is None:
                freight = _new_item(budget.project, OwnItem.Kind.MATERIAL, freight_name, "t", user_id)
                record.freight_item = freight
            else:
                _refresh(freight, freight_name, "t", user_id)
            own_compositions.replace_items(item, _freight_rows(freight))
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
