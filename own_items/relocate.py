"""Itens próprios gerados pelas telas acompanham o domínio do projeto.

As telas de materiais asfálticos (aquisição, transporte e frete), do
canteiro (composição e terreno do CMCC), da mobilização e da administração
local criam itens próprios no domínio do projeto (equipe ou dono). Se o projeto muda de
equipe (ou ganha dono/equipe depois de criado), esses itens ficavam no
domínio antigo e o cálculo não os achava ("Composition not found").

relocate_generated_items leva os itens gerados para os orçamentos do
projeto ao domínio atual dele. Código repetido no domínio novo ganha o
próximo livre (PC-, PM-...), trocado nas composições do orçamento e nos
itens das composições movidas. Recebe os modelos (os atuais ou os de uma
migration).
"""

from __future__ import annotations

from own_items.domain import domain_q, next_code


def _generated_ids(
    budget_ids, AsphaltComposition, CanteiroComposition, MobilizationComposition, LocalAdministrationComposition=None
) -> dict[int, set[int]]:
    """{id do item: ids dos orçamentos que o geraram}."""
    found: dict[int, set[int]] = {}

    def add(item_id, budget_id):
        if item_id:
            found.setdefault(item_id, set()).add(budget_id)

    for row in AsphaltComposition.objects.filter(budget_id__in=budget_ids).values(
        "budget_id", "acquisition_id", "transport_id", "combined_id", "freight_item_id"
    ):
        for name in ("acquisition_id", "transport_id", "combined_id", "freight_item_id"):
            add(row[name], row["budget_id"])
    for row in CanteiroComposition.objects.filter(budget_id__in=budget_ids).values("budget_id", "main_id", "cmcc_item_id"):
        add(row["main_id"], row["budget_id"])
        add(row["cmcc_item_id"], row["budget_id"])
    for row in MobilizationComposition.objects.filter(budget_id__in=budget_ids).values("budget_id", "main_id"):
        add(row["main_id"], row["budget_id"])
    if LocalAdministrationComposition is not None:
        for row in LocalAdministrationComposition.objects.filter(budget_id__in=budget_ids).values("budget_id", "main_id"):
            add(row["main_id"], row["budget_id"])
    return found


def relocate_generated_items(
    project,
    *,
    OwnItem,
    OwnCompositionItem,
    BudgetComposition,
    AsphaltComposition,
    CanteiroComposition,
    MobilizationComposition,
    # A migration 0003 roda antes de a administração local existir.
    LocalAdministrationComposition=None,
) -> list[str]:
    """Move os itens gerados para o domínio do projeto; devolve o que fez."""
    team_id, owner_id = project.team_id, project.owner_user_id
    budget_ids = list(project.budgets.values_list("pk", flat=True))
    if not budget_ids:
        return []
    generated = _generated_ids(
        budget_ids, AsphaltComposition, CanteiroComposition, MobilizationComposition, LocalAdministrationComposition
    )
    if not generated:
        return []
    items = list(OwnItem.objects.filter(pk__in=generated))
    target = domain_q(team_id, owner_id)
    moving = [
        item for item in items
        if not (item.team_id == team_id and (team_id is not None or item.owner_user_id == owner_id))
    ]
    if not moving:
        return []
    moving_ids = {item.pk for item in moving}
    used = set(OwnItem.objects.filter(target).exclude(pk__in=moving_ids).values_list("code", flat=True))
    renamed: dict[int, tuple[str, str]] = {}
    log: list[str] = []
    # Primeiro os que mantêm o código; depois os repetidos, com o próximo livre.
    keep = [item for item in moving if item.code not in used]
    clash = [item for item in moving if item.code in used]
    used |= {item.code for item in keep}
    for item in sorted(keep, key=lambda row: row.pk) + sorted(clash, key=lambda row: (row.kind, row.code, row.pk)):
        old = item.code
        if item in clash:
            item.code = next_code(item.kind, sorted(used))
            renamed[item.pk] = (old, item.code)
            used.add(item.code)
        item.team_id, item.owner_user_id = team_id, owner_id
        item.save(update_fields=["team_id", "owner_user_id", "code"])
        log.append(f"{old} → {item.code}" if old != item.code else old)
    for item_id, (old, new) in renamed.items():
        BudgetComposition.objects.filter(budget_id__in=generated[item_id], composition_id=old).update(composition_id=new)
        OwnCompositionItem.objects.filter(composition_id__in=moving_ids, code=old).update(code=new)
    return log


def relocate_for(project) -> list[str]:
    """Com os modelos atuais (projeto salvo com outra equipe ou dono)."""
    from app.models import BudgetComposition, CanteiroComposition
    from asphalt.models import AsphaltComposition
    from local_administration.models import LocalAdministrationComposition
    from mobilization.models import MobilizationComposition
    from own_items.models import OwnCompositionItem, OwnItem

    return relocate_generated_items(
        project,
        OwnItem=OwnItem,
        OwnCompositionItem=OwnCompositionItem,
        BudgetComposition=BudgetComposition,
        AsphaltComposition=AsphaltComposition,
        CanteiroComposition=CanteiroComposition,
        MobilizationComposition=MobilizationComposition,
        LocalAdministrationComposition=LocalAdministrationComposition,
    )
