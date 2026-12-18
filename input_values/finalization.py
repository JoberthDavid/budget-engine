"""13, passo 3: finalização do orçamento.

Finalizar:

1. calcula o orçamento como está (SICRO do dia + dados do orçamento);
2. copia do SICRO as estruturas de todas as composições da árvore (raízes,
   auxiliares, tempos fixos e transportes) que o orçamento ainda não tem;
   a composição própria (UC-19) é copiada do cadastro, em cada data-base
   em que aparece;
3. copia do SICRO o valor de todos os insumos usados que o orçamento ainda
   não tem (equipamento: hora produtiva e improdutiva); o insumo próprio
   entra com o preço do projeto já reajustado;
4. calcula de novo, agora só com as cópias, e guarda o resultado do
   orçamento e de cada plano de trabalho.

As cópias têm source FINALIZATION. Reabrir apaga as cópias e o registro da
finalização e volta o orçamento para ativo; o que o usuário gravou fica.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.db import transaction

from app.models import Budget
from input_values import structures
from input_values.models import BudgetCompositionStructure, BudgetFinalization, BudgetInputValue
from quotations.domain.sicro import PricebookError

# Grupos de item que apontam para outra composição.
CHILD_GROUPS = {"AX", "TF", "LN", "RP", "PV", "FO"}
PRICE = Decimal("0.0001")
COPY_JUSTIFICATION = "Cópia do SICRO na finalização do orçamento."
OWN_COPY_JUSTIFICATION = "Cópia do item próprio na finalização do orçamento."


class FinalizationError(Exception):
    """Finalização recusada: status HTTP e, quando houver, os avisos do cálculo."""

    def __init__(self, message: str, status: int = 409, issues: list | None = None):
        super().__init__(message)
        self.status = status
        self.issues = issues or []


def _calculate(request):
    from app.api.views import calculation_response_data, get_calculate_budget

    calculation_id, calculated, issues = get_calculate_budget().execute(request)
    errors = [issue for issue in issues if issue.severity == "ERROR"]
    if calculated is None or errors:
        raise FinalizationError(
            "O cálculo do orçamento tem erros: corrija antes de finalizar.",
            issues=[issue.__dict__ for issue in errors],
        )
    return calculation_response_data(calculation_id, calculated, issues)


def _fetch(source, codes, data_base: str) -> dict[str, dict]:
    if hasattr(source, "structures"):
        return source.structures(codes, data_base)
    found = {}
    for code in codes:
        data = source.structure(code, data_base)
        if data is not None:
            found[code] = data
    return found


def copy_structures(budget: Budget, user_id=None) -> tuple[int, list[str]]:
    """Copia as estruturas da árvore que o orçamento não tem. Devolve o
    número de cópias e os códigos que o SICRO não tem como composição."""
    existing = {
        (item.code, item.reference_base_date.isoformat()): item
        for item in budget.composition_structures.prefetch_related("items")
    }
    level = {
        (composition.composition_id, composition.reference_base_date.isoformat())
        for composition in budget.compositions.all()
    }
    source = structures.get_composition_source()
    # UC-19: composições próprias (completas) que o orçamento usa; a cópia
    # congela a estrutura do cadastro, que vale para o domínio inteiro.
    from own_items.compositions import budget_compositions, is_complete, structure_payload

    own = {item.code: structure_payload(item) for item in budget_compositions(budget) if is_complete(item)}
    seen: set[tuple[str, str]] = set()
    copied = 0
    missing: list[str] = []
    # Um nível da árvore por vez; uma consulta ao pricebook por data-base e
    # lote de códigos. Os filhos usam a data-base do pai.
    while level:
        to_fetch: dict[str, list[str]] = {}
        next_level: set[tuple[str, str]] = set()
        for key in sorted(level):
            seen.add(key)
            if key in existing:
                next_level |= {
                    (item.code, key[1]) for item in existing[key].items.all() if item.input_group in CHILD_GROUPS
                }
            elif key[0] in own:
                data = own[key[0]]
                _copy(budget, data, key[1], user_id, justification=OWN_COPY_JUSTIFICATION)
                copied += 1
                next_level |= _children(data, key[1])
            else:
                to_fetch.setdefault(key[1], []).append(key[0])
        for base, codes in to_fetch.items():
            found = _fetch(source, codes, base)
            for code in codes:
                data = found.get(code)
                if data is None:
                    missing.append(code)
                    continue
                _copy(budget, data, base, user_id)
                copied += 1
                next_level |= _children(data, base)
        level = next_level - seen
    return copied, sorted(set(missing))


def _copy(
    budget: Budget, data: dict, base: str, user_id, justification: str = COPY_JUSTIFICATION
) -> BudgetCompositionStructure:
    created = structures.copy_from_sicro(
        budget, data, date.fromisoformat(base), justification=justification, user_id=user_id
    )
    created.source = BudgetCompositionStructure.Source.FINALIZATION
    created.save(update_fields=["source"])
    return created


def _children(data: dict, base: str) -> set[tuple[str, str]]:
    return {
        (item["code"], base)
        for item in structures.sicro_items(data)
        if item["input_group"] in CHILD_GROUPS and item["code"]
    }


def copy_input_values(budget: Budget, user_id=None) -> int:
    """Copia o valor do SICRO de todos os insumos usados que o orçamento
    não tem (valorização do composition-engine, já com as estruturas)."""
    from app.api.abc_views import budget_calculation_request, get_composition_inputs
    from app.application.abc_inputs import value_compositions

    valued, issues, _ = value_compositions(budget_calculation_request(budget), get_composition_inputs())
    errors = [issue for issue in issues if issue.severity == "ERROR"]
    if errors:
        raise FinalizationError(
            "Não foi possível valorizar os insumos do orçamento: corrija antes de finalizar.",
            issues=[issue.__dict__ for issue in errors],
        )
    existing = {(item.code, item.classification) for item in budget.input_values.all()}
    from own_items.pricing import project_items

    own_codes = set(project_items(budget.project).values_list("code", flat=True))
    rows: dict[tuple[str, str], BudgetInputValue] = {}
    for composition in valued.values():
        for item in composition.inputs:
            if item.group == "EQ":
                prices = (("PR", item.productive_price), ("IM", item.unproductive_price))
            else:
                prices = (("", item.unit_price),)
            for classification, price in prices:
                key = (item.code, classification)
                if price is None or key in existing or key in rows:
                    continue
                value = Decimal(str(price)).quantize(PRICE)
                rows[key] = BudgetInputValue(
                    budget=budget,
                    code=item.code,
                    group=item.group,
                    classification=classification,
                    description=item.description[:250],
                    unit=item.unit[:30],
                    value=value,
                    sicro_value=value,
                    source=BudgetInputValue.Source.FINALIZATION,
                    justification=OWN_COPY_JUSTIFICATION if item.code in own_codes else COPY_JUSTIFICATION,
                    updated_by_user_id=user_id,
                )
    BudgetInputValue.objects.bulk_create(rows.values())
    return len(rows)


def finalize(budget: Budget, user_id=None) -> BudgetFinalization:
    from app.api.abc_views import budget_calculation_request
    from work_plans.application import plan_calculation_request

    if budget.status != Budget.Status.ACTIVE:
        raise FinalizationError("Só orçamento ativo pode ser finalizado.")
    try:
        with transaction.atomic():
            before = _calculate(budget_calculation_request(budget))
            structures_copied, missing = copy_structures(budget, user_id)
            input_values_copied = copy_input_values(budget, user_id)
            result = _calculate(budget_calculation_request(budget))
            plans = {
                str(plan.pk): _calculate(plan_calculation_request(plan))
                for plan in budget.work_plans.all()
            }
            result_budget = result.get("budget") or {}
            finalization = BudgetFinalization.objects.create(
                budget=budget,
                finalized_by_user_id=user_id,
                total_cost_before=(before.get("budget") or {}).get("total_cost"),
                total_cost=result_budget.get("total_cost"),
                total_price=result_budget.get("total_price"),
                input_values_copied=input_values_copied,
                structures_copied=structures_copied,
                missing_structures=missing,
                result=_json(result),
                plans=_json(plans),
            )
            budget.status = Budget.Status.FINALIZED
            budget.save(update_fields=["status", "updated_at"])
            return finalization
    except PricebookError as exc:
        raise FinalizationError(str(exc), status=502) from exc


def reopen(budget: Budget) -> None:
    if budget.status != Budget.Status.FINALIZED:
        raise FinalizationError("Só orçamento finalizado pode ser reaberto.")
    with transaction.atomic():
        budget.input_values.filter(source=BudgetInputValue.Source.FINALIZATION).delete()
        budget.composition_structures.filter(source=BudgetCompositionStructure.Source.FINALIZATION).delete()
        BudgetFinalization.objects.filter(budget=budget).delete()
        budget.status = Budget.Status.ACTIVE
        budget.save(update_fields=["status", "updated_at"])


def stored(budget: Budget) -> BudgetFinalization | None:
    if budget.status != Budget.Status.FINALIZED:
        return None
    return BudgetFinalization.objects.filter(budget=budget).first()


def summary(finalization: BudgetFinalization | None) -> dict | None:
    if finalization is None:
        return None
    return {
        "finalized_at": finalization.finalized_at.isoformat(),
        "finalized_by_user_id": finalization.finalized_by_user_id,
        "total_cost_before": structures.decimal_text(finalization.total_cost_before),
        "total_cost": structures.decimal_text(finalization.total_cost),
        "total_price": structures.decimal_text(finalization.total_price),
        "input_values_copied": finalization.input_values_copied,
        "structures_copied": finalization.structures_copied,
        "missing_structures": finalization.missing_structures,
        "plans": sorted(int(key) for key in finalization.plans),
    }


def _json(value):
    """Resposta do cálculo pronta para JSONField (Decimal e datas em texto)."""
    from rest_framework.utils.encoders import JSONEncoder
    import json

    return json.loads(json.dumps(value, cls=JSONEncoder))
