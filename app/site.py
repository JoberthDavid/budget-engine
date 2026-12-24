"""Ponto do canteiro de obras do orçamento (Budget.site_latitude/longitude).

Um ponto só por orçamento, escolhido no mapa da tela do canteiro, dos
materiais asfálticos ou do NER:

- materiais asfálticos: destino das refinarias e distribuidoras (km em
  linha reta e sugestão da via pavimentada);
- NER: vincular um cálculo ao orçamento leva o ponto para o local do
  cálculo; mudar o ponto em outra tela recalcula o NER vinculado no novo
  ponto, com o mesmo número de estações e o mesmo ajuste.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.models import Budget

PLACES = Decimal("0.000001")


def site_point(budget: Budget) -> tuple[Decimal, Decimal] | None:
    if budget.site_latitude is None or budget.site_longitude is None:
        return None
    return budget.site_latitude, budget.site_longitude


def site_payload(budget: Budget) -> dict:
    return {
        "latitude": None if budget.site_latitude is None else str(budget.site_latitude),
        "longitude": None if budget.site_longitude is None else str(budget.site_longitude),
    }


@dataclass
class SiteChange:
    changed: bool = False
    messages: list[str] = field(default_factory=list)


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return Decimal(a).quantize(PLACES) == Decimal(b).quantize(PLACES)


def set_site_point(budget: Budget, latitude, longitude, *, recalculate_ner: bool = True) -> SiteChange:
    """Grava o ponto (None, None apaga). Com NER vinculado em outro local,
    recalcula o NER no ponto novo (recalculate_ner=False: quem chama é o
    próprio NER)."""
    latitude = None if latitude is None else Decimal(latitude).quantize(PLACES)
    longitude = None if longitude is None else Decimal(longitude).quantize(PLACES)
    result = SiteChange()
    if _same(budget.site_latitude, latitude) and _same(budget.site_longitude, longitude):
        return result
    budget.site_latitude, budget.site_longitude = latitude, longitude
    budget.save(update_fields=["site_latitude", "site_longitude", "updated_at"])
    result.changed = True
    if recalculate_ner and latitude is not None and longitude is not None:
        message = _recalculate_ner(budget, latitude, longitude)
        if message:
            result.messages.append(message)
    return result


def _recalculate_ner(budget: Budget, latitude: Decimal, longitude: Decimal) -> str:
    from ner.application.calculate_ner import CalculateNERService
    from ner.application.save_ner_calculation import SaveNERCalculationService
    from ner.domain.exceptions import NERCalculationError
    from ner.domain.station_provider import StationProviderError
    from ner.models import BudgetMowingWorkload

    workload = BudgetMowingWorkload.objects.select_related("calculation", "location").filter(budget=budget).first()
    if workload is None:
        return ""
    location = workload.location
    if _same(location.latitude, latitude) and _same(location.longitude, longitude):
        return ""
    previous = workload.calculation
    try:
        result = CalculateNERService().execute(
            latitude=latitude,
            longitude=longitude,
            station_count=previous.station_count,
            adjustment=previous.adjustment,
        )
        calculation = SaveNERCalculationService().execute(
            result=result,
            location_name=f"Canteiro do orçamento {budget.pk}",
            location_description="Recalculado ao mudar o ponto do canteiro de obras.",
        )
    except (NERCalculationError, StationProviderError) as exc:
        return f"O NER vinculado não foi recalculado no ponto novo: {exc}"
    workload.calculation = calculation
    workload.location_id = calculation.location_id
    workload.save(update_fields=["calculation", "location"])

    from work_plans.application import sync_budget_quantities

    sync_budget_quantities(budget)
    if calculation.ner == previous.ner:
        return f"NER recalculado no ponto do canteiro: continua {calculation.ner}."
    return f"NER recalculado no ponto do canteiro: {previous.ner} → {calculation.ner}."
