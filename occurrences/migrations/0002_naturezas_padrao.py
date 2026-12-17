from django.db import migrations

# Naturezas dos locais de fornecimento (UC15). Ficam ativas para o
# cadastro pela tela; o admin pode acrescentar outras.
NATURES = [
    ("pedreira", "Pedreira", "AGREGADOS", "Brita, pó de pedra e pedra de mão."),
    ("areal", "Areal", "AGREGADOS", "Areia natural."),
    ("jazida", "Jazida", "AGREGADOS", "Solo, cascalho e material de empréstimo."),
    ("usina-asfaltica", "Usina asfáltica", "USINAS", "Concreto asfáltico e misturas."),
    ("usina-concreto", "Usina de concreto", "USINAS", "Concreto usinado."),
    ("distribuidora-asfalto", "Distribuidora de asfalto", "ASFALTO", "CAP, emulsões e asfaltos diluídos."),
    ("comercio", "Comércio de materiais", "COMERCIO", "Loja ou depósito de materiais."),
    ("canteiro", "Canteiro de obra", "OBRA", "Canteiro, depósito ou estoque da obra."),
]


def create_natures(apps, schema_editor):
    MaterialNature = apps.get_model("occurrences", "MaterialNature")
    for code, name, group, description in NATURES:
        MaterialNature.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "group_code": group,
                "icon_key": code,
                "description": description,
                "active": True,
            },
        )


def remove_natures(apps, schema_editor):
    MaterialNature = apps.get_model("occurrences", "MaterialNature")
    MaterialNature.objects.filter(
        code__in=[code for code, *_ in NATURES],
        location_links__isnull=True,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("occurrences", "0001_initial")]

    operations = [migrations.RunPython(create_natures, remove_natures)]
