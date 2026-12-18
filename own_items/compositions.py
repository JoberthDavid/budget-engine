"""Composições próprias (UC-19, passo 2).

A composição própria é um OwnItem do tipo CO com cabeçalho (unidade,
produção, FIC, grupo) e itens (OwnCompositionItem) do SICRO ou próprios.
Vai ao composition-engine no mesmo corpo das estruturas do orçamento
(13.2), que nunca são buscadas no pricebook, e vale em qualquer data-base
de referência: as auxiliares do SICRO dentro dela usam a data-base da
composição do orçamento.
"""

from __future__ import annotations

from decimal import Decimal

from own_items import domain
from own_items.models import OwnCompositionItem, OwnItem

# Grupo do item na estrutura -> lista do composition-engine.
LIST_OF_GROUP = {
    "EQ": "equipments",
    "MO": "workmen",
    "MA": "materials",
    "AX": "activities",
    "TF": "activities",
    "LN": "transports",
    "RP": "transports",
    "PV": "transports",
    "FO": "transports",
}
LISTS = ("equipments", "workmen", "materials", "activities", "transports")
# Tipo do item próprio que cada grupo aceita.
KIND_OF_GROUP = {"EQ": "EQ", "MO": "MO", "MA": "MA", "AX": "CO"}

# Data-base "qualquer": a composição própria vale em todas.
ANY_BASE_DATE = "*"


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def structure_payload(item: OwnItem) -> dict:
    """A composição própria no formato que o composition-engine recebe."""
    lists: dict[str, list] = {key: [] for key in LISTS}
    for row in item.composition_items.all():
        lists[LIST_OF_GROUP[row.input_group]].append(
            {
                "id": row.pk or 0,
                "input_group": row.input_group,
                "generic_item": row.code,
                "generic_description": row.description,
                "unit": row.unit,
                "input_quantity": _text(row.quantity),
                "input_use": _text(row.input_use),
                "proprietary_item": row.proprietary_item or None,
            }
        )
    return {
        "id": 0,
        "generic_item": item.code,
        "composition_group": item.composition_group,
        "generic_description": item.description,
        "unit": item.unit,
        "fic": _text(item.fic),
        "production": _text(item.production),
        **lists,
    }


def is_complete(item: OwnItem) -> bool:
    return bool(item.production and item.production > 0)


def domain_compositions(project) -> dict[str, OwnItem]:
    """Composições próprias que o projeto pode usar, com os itens."""
    return {
        item.code: item
        for item in OwnItem.objects.filter(domain.project_domain_q(project), kind=OwnItem.Kind.COMPOSITION)
        .prefetch_related("composition_items")
    }


def reachable(start_codes, compositions: dict[str, OwnItem]) -> list[OwnItem]:
    """Composições próprias alcançadas a partir dos códigos, pelas
    auxiliares (AX) próprias, em ordem de descoberta."""
    found: dict[str, OwnItem] = {}
    pending = [code for code in start_codes if code in compositions]
    while pending:
        code = pending.pop(0)
        if code in found:
            continue
        item = compositions[code]
        found[code] = item
        pending.extend(
            row.code
            for row in item.composition_items.all()
            if row.input_group == "AX" and row.code in compositions and row.code not in found
        )
    return list(found.values())


def budget_start_codes(budget) -> set[str]:
    """Códigos de composição que o orçamento usa diretamente: as das
    composições dos serviços e as auxiliares das estruturas (13.2)."""
    from input_values.models import BudgetCompositionStructureItem

    codes = set(budget.compositions.values_list("composition_id", flat=True))
    codes |= set(
        BudgetCompositionStructureItem.objects.filter(structure__budget=budget, input_group="AX").values_list(
            "code", flat=True
        )
    )
    return codes


def budget_compositions(budget) -> list[OwnItem]:
    """Composições próprias que o cálculo do orçamento precisa."""
    compositions = domain_compositions(budget.project)
    if not compositions:
        return []
    return reachable(budget_start_codes(budget), compositions)


def cycle_path(code: str, children: list[str], compositions: dict[str, OwnItem]) -> list[str] | None:
    """Caminho de volta à própria composição, se os filhos novos o criam."""

    def walk(current: str, path: list[str], seen: set[str]) -> list[str] | None:
        if current == code:
            return path
        if current in seen or current not in compositions:
            return None
        seen.add(current)
        for row in compositions[current].composition_items.all():
            if row.input_group == "AX":
                found = walk(row.code, [*path, row.code], seen)
                if found:
                    return found
        return None

    seen: set[str] = set()
    for child in children:
        found = walk(child, [code, child], seen)
        if found:
            return found
    return None


def item_problems(items: list[dict], own_items: dict[str, OwnItem]) -> list[str]:
    """Itens próprios no grupo errado (material no lugar de equipamento,
    composição fora de AX...)."""
    problems = []
    for row in items:
        own = own_items.get(row["code"])
        if own is None:
            continue
        expected = KIND_OF_GROUP.get(row["input_group"])
        if expected != own.kind:
            problems.append(
                f"{own.code} é item próprio do tipo {own.get_kind_display().lower()}"
                f" e não cabe no grupo {row['input_group']}."
            )
    return problems


def replace_items(item: OwnItem, items: list[dict]) -> None:
    item.composition_items.all().delete()
    OwnCompositionItem.objects.bulk_create(
        [
            OwnCompositionItem(
                composition=item,
                position=position,
                input_group=row["input_group"],
                code=row["code"],
                description=row.get("description", ""),
                unit=row.get("unit", ""),
                quantity=row["quantity"],
                input_use=row.get("input_use"),
                proprietary_item=row.get("proprietary_item", "") or "",
            )
            for position, row in enumerate(items, start=1)
        ]
    )
