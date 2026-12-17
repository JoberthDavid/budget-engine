"""Apaga os serviços de transporte do comportamento antigo do UC-10.

Antes, o modo SERVICES criava um serviço por composição de transporte
(generated_transport_code). Agora as composições de transporte entram no
serviço da composição principal (transport_parent, migration 0007), e os
serviços antigos só confundiam a lista de serviços. São dados derivados:
uma nova importação (Transportes › Importar transportes nos serviços)
refaz o transporte nos serviços certos.
"""

from django.db import migrations


def remove_generated_transport_services(apps, schema_editor):
    BudgetService = apps.get_model("app", "BudgetService")
    BudgetComposition = apps.get_model("app", "BudgetComposition")

    legacy = BudgetService.objects.exclude(generated_transport_code="")
    BudgetComposition.objects.filter(service__in=legacy).delete()
    legacy.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0007_composicao_de_transporte_do_servico"),
    ]

    operations = [
        migrations.RunPython(remove_generated_transport_services, migrations.RunPython.noop),
    ]
