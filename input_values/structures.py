"""13, passo 2: estruturas de composição do orçamento.

- Copiar a composição do SICRO (pricebook-engine, buscar-composicoes na
  data-base da estrutura) para o orçamento.
- Montar o corpo que o composition-engine recebe em "compositions".
- Comparar a estrutura do orçamento com a original do SICRO.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from input_values.models import BudgetCompositionStructure, BudgetCompositionStructureItem
from quotations.adapters.pricebook_prices import _PricebookReader
from quotations.domain.sicro import PricebookError

COMPOSITIONS_PATH = "/api/integrations/pricebook-engine/buscar-composicoes/"
STRUCTURE_BATCH = 20

# Lista do formato do pricebook em que fica cada grupo de item.
LIST_OF_GROUP = {
    "EQ": "equipments",
    "MO": "workmen",
    "MA": "materials",
    "AX": "activities",
    "TF": "transports",
    "LN": "transports",
    "RP": "transports",
    "PV": "transports",
    "FO": "transports",
}
LISTS = ("equipments", "workmen", "materials", "activities", "transports")
GROUP_ORDER = {group: index for index, group in enumerate(("EQ", "MO", "MA", "AX", "TF", "LN", "RP", "PV", "FO"))}


class PricebookCompositionAdapter(_PricebookReader):
    what = "a composição"

    def structure(self, code: str, data_base: str) -> dict | None:
        rows = self._rows(COMPOSITIONS_PATH, {"generic_item__code__in": code, "data_base": data_base})
        return next((row for row in rows if str(row.get("generic_item")) == code), None)

    def structures(self, codes, data_base: str) -> dict[str, dict]:
        """Várias composições de uma vez (finalização), por código."""
        found: dict[str, dict] = {}
        unique = sorted(set(codes))
        for start in range(0, len(unique), STRUCTURE_BATCH):
            batch = unique[start:start + STRUCTURE_BATCH]
            rows = self._rows(
                COMPOSITIONS_PATH,
                {"generic_item__code__in": ",".join(batch), "data_base": data_base, "limit": str(len(batch) * 2)},
            )
            for row in rows:
                code = str(row.get("generic_item"))
                if code in batch:
                    found.setdefault(code, row)
        return found


def get_composition_source():
    """Porta da composição do SICRO (trocada nos testes)."""
    return PricebookCompositionAdapter()


def _decimal(value, default=None) -> Decimal | None:
    if value is None or value == "":
        return default
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise PricebookError("Resposta fora do contrato ao ler a composição do pricebook-engine.") from exc


def sicro_items(data: dict) -> list[dict]:
    """Itens da estrutura do SICRO, em ordem: grupo e posição de origem."""
    items = []
    for key in LISTS:
        for row in data.get(key) or []:
            group = str(row.get("input_group") or "")
            if group == "FR":
                group = "FO"
            if group not in LIST_OF_GROUP:
                continue
            items.append(
                {
                    "input_group": group,
                    "code": str(row.get("generic_item") or ""),
                    "description": str(row.get("generic_description") or ""),
                    "unit": str(row.get("unit") or ""),
                    "quantity": _decimal(row.get("input_quantity"), Decimal("0")),
                    "input_use": _decimal(row.get("input_use")),
                    "proprietary_item": str(row.get("proprietary_item") or ""),
                }
            )
    return sorted(items, key=lambda item: GROUP_ORDER[item["input_group"]])


def copy_from_sicro(budget, data: dict, reference_base_date, *, justification="", user_id=None):
    structure = BudgetCompositionStructure.objects.create(
        budget=budget,
        code=str(data["generic_item"]),
        reference_base_date=reference_base_date,
        composition_group=str(data.get("composition_group") or ""),
        description=str(data.get("generic_description") or ""),
        unit=str(data.get("unit") or ""),
        production=_decimal(data.get("production"), Decimal("1")),
        fic=_decimal(data.get("fic"), Decimal("0")),
        sicro_data=data,
        justification=justification,
        updated_by_user_id=user_id,
    )
    replace_items(structure, sicro_items(data))
    return structure


def replace_items(structure: BudgetCompositionStructure, items: list[dict]) -> None:
    structure.items.all().delete()
    BudgetCompositionStructureItem.objects.bulk_create(
        [
            BudgetCompositionStructureItem(
                structure=structure,
                position=position,
                input_group=item["input_group"],
                code=item["code"],
                description=item.get("description", ""),
                unit=item.get("unit", ""),
                quantity=item["quantity"],
                input_use=item.get("input_use"),
                proprietary_item=item.get("proprietary_item", "") or "",
            )
            for position, item in enumerate(items, start=1)
        ]
    )


def engine_payload(structure: BudgetCompositionStructure) -> dict:
    """A estrutura no formato que o composition-engine recebe."""
    lists: dict[str, list] = {key: [] for key in LISTS}
    for item in structure.items.all():
        lists[LIST_OF_GROUP[item.input_group]].append(
            {
                "id": item.pk or 0,
                "input_group": item.input_group,
                "generic_item": item.code,
                "generic_description": item.description,
                "unit": item.unit,
                "input_quantity": decimal_text(item.quantity),
                "input_use": decimal_text(item.input_use),
                "proprietary_item": item.proprietary_item or None,
            }
        )
    return {
        "id": 0,
        "generic_item": structure.code,
        "composition_group": structure.composition_group,
        "generic_description": structure.description,
        "unit": structure.unit,
        "fic": decimal_text(structure.fic),
        "production": decimal_text(structure.production),
        **lists,
    }


def _key(item: dict) -> tuple[str, str]:
    return item["input_group"], item["code"]


def decimal_text(value: Decimal | None) -> str | None:
    """Decimal em notação fixa: str(Decimal("0E-7")) daria "0E-7"."""
    return None if value is None else format(value, "f")


def differences(structure: BudgetCompositionStructure) -> dict:
    """Itens do orçamento marcados (UNCHANGED, CHANGED, ADDED) e os itens do
    SICRO que saíram. Itens repetidos (mesmo grupo e código) comparam na
    ordem em que aparecem."""
    original = sicro_items(structure.sicro_data or {})
    pending: dict[tuple[str, str], list[dict]] = {}
    for item in original:
        pending.setdefault(_key(item), []).append(item)

    items = []
    for item in structure.items.all():
        current = {
            "input_group": item.input_group,
            "code": item.code,
            "quantity": item.quantity,
            "input_use": item.input_use,
        }
        matches = pending.get(_key(current)) or []
        before = matches.pop(0) if matches else None
        if before is None:
            status = "ADDED"
        elif before["quantity"] != item.quantity or (before["input_use"] or None) != (item.input_use or None):
            status = "CHANGED"
        else:
            status = "UNCHANGED"
        items.append(
            {
                "id": item.pk,
                "input_group": item.input_group,
                "code": item.code,
                "description": item.description,
                "unit": item.unit,
                "quantity": decimal_text(item.quantity),
                "input_use": decimal_text(item.input_use),
                # Transporte: item transportado (material ou produto de auxiliar).
                "proprietary_item": item.proprietary_item,
                "sicro_quantity": None if before is None else decimal_text(before["quantity"]),
                "sicro_input_use": None if before is None else decimal_text(before["input_use"]),
                "status": status,
            }
        )
    removed = [
        {
            "input_group": item["input_group"],
            "code": item["code"],
            "description": item["description"],
            "unit": item["unit"],
            "sicro_quantity": decimal_text(item["quantity"]),
        }
        for rest in pending.values()
        for item in rest
    ]
    header_changed = (
        _decimal((structure.sicro_data or {}).get("production"), Decimal("1")) != structure.production
        or _decimal((structure.sicro_data or {}).get("fic"), Decimal("0")) != structure.fic
    )
    return {
        "items": items,
        "removed": removed,
        "changed": header_changed or bool(removed) or any(item["status"] != "UNCHANGED" for item in items),
    }
