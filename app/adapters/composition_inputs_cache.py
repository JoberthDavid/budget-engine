"""Cache dos insumos valorizados por composição, na base do budget-engine.

Lê e grava em lote, na thread do pedido: as chamadas paralelas ao
composition-engine só acontecem para o que faltou no cache.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from app.models import CompositionInputsCache
from app.ports.composition_calculator import (
    CompositionInputsCachePort,
    CompositionInputsKey,
    ValuedComposition,
    ValuedInput,
)

_DECIMAL_FIELDS = (
    "quantity",
    "unit_price",
    "productive_quantity",
    "unproductive_quantity",
    "productive_price",
    "unproductive_price",
    "total_cost",
)

# Lote de chaves por consulta (limite de parâmetros do SQLite).
_BATCH = 100

# Versão da valorização no payload. 2: o composition-engine atribui os
# arredondamentos do SICRO aos insumos, nível a nível; linhas de versão
# anterior não valem e são recalculadas.
CACHE_VERSION = 2


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _decimal(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def to_payload(valued: ValuedComposition) -> dict:
    return {
        "version": CACHE_VERSION,
        "composition_id": valued.composition_id,
        "reference_base_date": valued.reference_base_date,
        "unit_cost": str(valued.unit_cost),
        "inputs_cost": str(valued.inputs_cost),
        "fic_cost": str(valued.fic_cost),
        "unallocated_cost": str(valued.unallocated_cost),
        "inputs": [
            {
                "group": item.group,
                "code": item.code,
                "description": item.description,
                "unit": item.unit,
                **{field: _text(getattr(item, field)) for field in _DECIMAL_FIELDS},
            }
            for item in valued.inputs
        ],
    }


def from_payload(payload: dict) -> ValuedComposition:
    return ValuedComposition(
        composition_id=payload["composition_id"],
        reference_base_date=payload["reference_base_date"],
        unit_cost=Decimal(payload["unit_cost"]),
        inputs_cost=Decimal(payload["inputs_cost"]),
        fic_cost=Decimal(payload["fic_cost"]),
        unallocated_cost=Decimal(payload["unallocated_cost"]),
        inputs=tuple(
            ValuedInput(
                group=item["group"],
                code=item["code"],
                description=item["description"],
                unit=item["unit"],
                **{field: _decimal(item[field]) for field in _DECIMAL_FIELDS},
            )
            for item in payload["inputs"]
        ),
    )


def _key_of(row: CompositionInputsCache) -> CompositionInputsKey:
    return CompositionInputsKey(
        source_file_uf=row.source_file_uf,
        methodology=row.methodology,
        type_system=row.type_system,
        monetary_base_date=row.monetary_base_date.isoformat(),
        composition_id=row.composition_id,
        reference_base_date=row.reference_base_date.isoformat(),
    )


def _fields_of(key: CompositionInputsKey) -> dict:
    return {
        "source_file_uf": key.source_file_uf,
        "methodology": key.methodology,
        "type_system": key.type_system,
        "monetary_base_date": date.fromisoformat(key.monetary_base_date),
        "composition_id": key.composition_id,
        "reference_base_date": date.fromisoformat(key.reference_base_date),
    }


class DjangoCompositionInputsCache(CompositionInputsCachePort):
    def __init__(self, ttl_days: int | None = None):
        self.ttl_days = (
            settings.ABC_INPUTS_CACHE_TTL_DAYS if ttl_days is None else ttl_days
        )

    @property
    def enabled(self) -> bool:
        return self.ttl_days > 0

    def get_many(self, keys):
        if not self.enabled or not keys:
            return {}

        wanted = set(keys)
        fresh_since = timezone.now() - timedelta(days=self.ttl_days)
        found: dict[CompositionInputsKey, ValuedComposition] = {}

        for start in range(0, len(keys), _BATCH):
            condition = Q()
            for key in keys[start:start + _BATCH]:
                condition |= Q(**_fields_of(key))

            rows = CompositionInputsCache.objects.filter(
                condition,
                calculated_at__gte=fresh_since,
            )
            for row in rows:
                key = _key_of(row)
                if key in wanted and row.payload.get("version") == CACHE_VERSION:
                    found[key] = from_payload(row.payload)

        return found

    def save_many(self, valued):
        if not self.enabled or not valued:
            return

        now = timezone.now()
        CompositionInputsCache.objects.bulk_create(
            [
                CompositionInputsCache(
                    **_fields_of(key),
                    payload=to_payload(composition),
                    calculated_at=now,
                )
                for key, composition in valued.items()
            ],
            update_conflicts=True,
            unique_fields=[
                "source_file_uf",
                "methodology",
                "type_system",
                "monetary_base_date",
                "composition_id",
                "reference_base_date",
            ],
            update_fields=["payload", "calculated_at"],
        )
