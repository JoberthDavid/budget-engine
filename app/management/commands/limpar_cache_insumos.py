"""Apaga o cache dos insumos valorizados (curva ABC de insumos).

Use depois de recarregar uma data-base no pricebook ou de mudar a regra de
cálculo no composition-engine. Sem filtros, apaga tudo.
"""

from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from app.models import CompositionInputsCache


def _month(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(f"Data inválida: {value} (use AAAA-MM-DD).") from exc


class Command(BaseCommand):
    help = "Apaga o cache dos insumos valorizados por composição."

    def add_arguments(self, parser):
        parser.add_argument("--uf", help="Só esta UF (ex.: GO).")
        parser.add_argument(
            "--data-base",
            help="Só esta data-base, de referência ou monetária (AAAA-MM-DD).",
        )
        parser.add_argument("--composicao", help="Só esta composição.")
        parser.add_argument(
            "--expirados",
            action="store_true",
            help="Só os que passaram de ABC_INPUTS_CACHE_TTL_DAYS.",
        )

    def handle(self, *args, **options):
        rows = CompositionInputsCache.objects.all()

        if options["uf"]:
            rows = rows.filter(source_file_uf=options["uf"].upper())
        if options["composicao"]:
            rows = rows.filter(composition_id=options["composicao"])
        if options["data_base"]:
            base = _month(options["data_base"])
            rows = rows.filter(Q(monetary_base_date=base) | Q(reference_base_date=base))
        if options["expirados"]:
            limit = timezone.now() - timedelta(days=max(settings.ABC_INPUTS_CACHE_TTL_DAYS, 0))
            rows = rows.filter(calculated_at__lt=limit)

        deleted, _ = rows.delete()
        self.stdout.write(f"{deleted} composição(ões) apagada(s) do cache.")
