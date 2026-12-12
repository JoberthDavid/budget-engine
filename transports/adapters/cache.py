"""Cache dos fatores de transporte por composição e data-base de referência.

Os fatores só dependem da estrutura (o analítico do mês), que não muda:
o cache não expira; o relatório pode pedir para recalcular.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.utils import timezone

from transports.domain.report import TransportFactor
from transports.models import CompositionTransportsCache

_FIELDS = (
    "item_code",
    "item_description",
    "item_unit",
    "item_group",
    "via",
    "transport_code",
    "transport_description",
    "transport_unit",
)

Key = tuple[str, str]


def to_payload(factors: list[TransportFactor]) -> list[dict]:
    return [
        {**{name: getattr(item, name) for name in _FIELDS}, "factor": str(item.factor)}
        for item in factors
    ]


def from_payload(payload: list[dict]) -> list[TransportFactor]:
    return [
        TransportFactor(
            **{name: item[name] for name in _FIELDS},
            factor=Decimal(item["factor"]),
        )
        for item in payload
    ]


class TransportFactorsCache:
    def get_many(self, keys: list[Key]) -> dict[Key, list[TransportFactor]]:
        if not keys:
            return {}
        codes = {code for code, _ in keys}
        wanted = set(keys)
        found: dict[Key, list[TransportFactor]] = {}
        for row in CompositionTransportsCache.objects.filter(composition_id__in=codes):
            key = (row.composition_id, row.reference_base_date.isoformat())
            if key in wanted:
                found[key] = from_payload(row.payload)
        return found

    def save_many(self, values: dict[Key, list[TransportFactor]]) -> None:
        now = timezone.now()
        for (code, reference), factors in values.items():
            CompositionTransportsCache.objects.update_or_create(
                composition_id=code,
                reference_base_date=date.fromisoformat(reference),
                defaults={"payload": to_payload(factors), "calculated_at": now},
            )
