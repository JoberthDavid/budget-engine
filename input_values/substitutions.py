"""Cotações: substituição de itens do SICRO por insumos novos no orçamento.

Equipamento, material e mão de obra viram valores de insumo do item do
SICRO (com o código e a descrição do substituto, para a linha do cálculo).
Atividade auxiliar vira uma estrutura do orçamento com preço fechado: um
material próprio (o substituto) com quantidade 1 e produção 1, de modo que o
custo unitário da auxiliar é o valor cotado. As duas valem em todo o
orçamento, em qualquer nível da árvore e em qualquer data-base.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from app.domain.models import InputValueInput
from input_values.models import BudgetInputSubstitution

Group = BudgetInputSubstitution.Group
logger = logging.getLogger(__name__)


def substitutions(budget) -> list[BudgetInputSubstitution]:
    return list(budget.input_substitutions.all())


def priced_substitutions(budget, issues: list[tuple[str, str]]) -> list[BudgetInputSubstitution]:
    """As substituições com valor para o cálculo. Material asfáltico: o preço
    é recalculado agora (ANP reajustada + ICMS + PIS + COFINS, tela de materiais
    asfálticos); sem preço, o item fica com o valor do SICRO e vira aviso."""
    rows = substitutions(budget)
    asphalt = [row for row in rows if row.source == BudgetInputSubstitution.Source.ASPHALT]
    if not asphalt:
        return rows
    from asphalt.application import composition_prices
    from quotations.domain.sicro import PricebookError

    try:
        prices, _ = composition_prices(budget)
    except PricebookError as exc:  # pricebook fora do ar: o cálculo segue com o SICRO
        prices = {}
        error = str(exc)
    except Exception:  # noqa: BLE001 - um erro dos asfálticos não derruba o cálculo do orçamento
        logger.exception("Preço dos materiais asfálticos do orçamento %s", budget.pk)
        prices = {}
        error = "erro no cálculo dos materiais asfálticos (veja o log do budget-engine)"
    else:
        error = None
    from anp.application import budget_links, substitution_description

    # A descrição vem do produto da ANP vinculado agora.
    names = {link.sicro_code: link.anp_product_name for link in budget_links(budget)}
    result = [row for row in rows if row.source != BudgetInputSubstitution.Source.ASPHALT]
    for row in asphalt:
        if names.get(row.sicro_code):
            row.description = substitution_description(names[row.sicro_code])
        price = prices.get(row.sicro_code)
        if price is None or price.price is None:
            reason = error or (price.error if price else "material fora da lista de materiais asfálticos")
            issues.append((row.sicro_code, f"{row.sicro_code}: sem preço calculado de material asfáltico ({reason}); "
                                           "usado o valor do SICRO."))
            continue
        row.value = price.price
        result.append(row)
    return result


def substituted_codes(rows: list[BudgetInputSubstitution]) -> set[str]:
    return {row.sicro_code for row in rows}


def engine_values(rows: list[BudgetInputSubstitution]) -> list[InputValueInput]:
    values: list[InputValueInput] = []
    for row in rows:
        if row.group == Group.AUXILIARY:
            # O substituto é o material da estrutura de preço fechado.
            values.append(
                InputValueInput(
                    code=row.code, value=row.value, own=True, group="MA", unit=row.sicro_unit or "un"
                )
            )
            continue
        pairs = (
            [("PR", row.productive_value), ("IM", row.unproductive_value)]
            if row.group == Group.EQUIPMENT
            else [(None, row.value)]
        )
        for classification, value in pairs:
            values.append(
                InputValueInput(
                    code=row.sicro_code,
                    value=value,
                    classification=classification,
                    group=row.group,
                    unit=row.sicro_unit or None,
                    substitute_code=row.code,
                    substitute_description=row.description,
                )
            )
    return values


def structure_payloads(rows: list[BudgetInputSubstitution]) -> list[dict]:
    """Auxiliares substituídas, no formato do composition-engine."""
    payloads = []
    for row in rows:
        if row.group != Group.AUXILIARY:
            continue
        unit = row.sicro_unit or "un"
        payloads.append(
            {
                "id": 0,
                "generic_item": row.sicro_code,
                "composition_group": "",
                "generic_description": f"{row.description} (cotação no lugar de {row.sicro_code})",
                "unit": unit,
                "fic": "0",
                "production": "1",
                "equipments": [],
                "workmen": [],
                "materials": [
                    {
                        "id": 0,
                        "input_group": "MA",
                        "generic_item": row.code,
                        "generic_description": row.description,
                        "unit": unit,
                        "input_quantity": str(Decimal(1)),
                        "input_use": None,
                        "proprietary_item": None,
                    }
                ],
                "activities": [],
                "transports": [],
            }
        )
    return payloads
