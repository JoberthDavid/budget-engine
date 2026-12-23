"""Leva ao domínio do projeto os itens próprios gerados pelas telas.

Projetos que ganharam equipe ou dono depois de criados deixaram as
composições de aquisição, transporte, canteiro e mobilização no domínio
antigo (às vezes sem equipe e sem dono), e o cálculo não as achava.
"""

from django.db import migrations


def forwards(apps, schema_editor):
    from own_items.relocate import relocate_generated_items

    Project = apps.get_model("app", "Project")
    models = {
        "OwnItem": apps.get_model("own_items", "OwnItem"),
        "OwnCompositionItem": apps.get_model("own_items", "OwnCompositionItem"),
        "BudgetComposition": apps.get_model("app", "BudgetComposition"),
        "AsphaltComposition": apps.get_model("asphalt", "AsphaltComposition"),
        "CanteiroComposition": apps.get_model("app", "CanteiroComposition"),
        "MobilizationComposition": apps.get_model("mobilization", "MobilizationComposition"),
    }
    for project in Project.objects.all():
        relocate_generated_items(project, **models)


class Migration(migrations.Migration):
    dependencies = [
        ("own_items", "0002_composicoes_proprias"),
        ("app", "0019_cp_informado"),
        ("asphalt", "0011_hipotese_de_icms"),
        ("mobilization", "0002_composicao_da_mobilizacao"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
