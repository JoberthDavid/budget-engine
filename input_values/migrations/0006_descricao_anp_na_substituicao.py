"""Substituições de material asfáltico com a descrição da ANP vinculada.

O material que substitui o asfáltico do SICRO passou a levar a descrição do
produto da ANP vinculado (app anp) no lugar da descrição do SICRO. Orçamentos
finalizados não mudam.
"""

from django.db import migrations


def anp_descriptions(apps, schema_editor):
    Substitution = apps.get_model("input_values", "BudgetInputSubstitution")
    Link = apps.get_model("anp", "BudgetAnpMaterial")
    names = {(link.budget_id, link.sicro_code): link.anp_product_name for link in Link.objects.all()}
    rows = Substitution.objects.filter(source="ASPHALT").exclude(budget__status="FINALIZED")
    for row in rows:
        name = names.get((row.budget_id, row.sicro_code))
        if name:
            row.description = f"{name} (ANP + ICMS + PIS + COFINS)"[:250]
            row.save(update_fields=["description"])


class Migration(migrations.Migration):
    dependencies = [
        ("input_values", "0005_substituicao_asfaltica"),
        ("anp", "0001_vinculo_sicro_anp"),
    ]

    operations = [migrations.RunPython(anp_descriptions, migrations.RunPython.noop)]
