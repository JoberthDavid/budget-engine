"""Tira dos orçamentos a antiga principal "Fornecimento e transporte de
<material>" (material + transporte), substituída por "Aquisição de" e
"Transporte de" (0006).

Em cada orçamento que não está finalizado (finalizado não muda):
- remove a composição do serviço (o serviço fica, com as outras
  composições, a quantidade e as medições nos planos) e a estrutura da
  composição guardada no orçamento, se houver;
- desliga a composição do registro da tela (combined).

A composição própria é apagada do cadastro só quando ninguém mais a usa
(preço, outra composição própria, outro orçamento ou estrutura). A
composição "Transporte de" fica.
"""

from django.db import migrations

FINALIZED = "FINALIZED"


def _in_use(apps, item) -> bool:
    Project = apps.get_model("app", "Project")
    BudgetComposition = apps.get_model("app", "BudgetComposition")
    OwnItem = apps.get_model("own_items", "OwnItem")
    OwnItemPrice = apps.get_model("own_items", "OwnItemPrice")
    OwnCompositionItem = apps.get_model("own_items", "OwnCompositionItem")
    StructureItem = apps.get_model("input_values", "BudgetCompositionStructureItem")
    Structure = apps.get_model("input_values", "BudgetCompositionStructure")
    AsphaltComposition = apps.get_model("asphalt", "AsphaltComposition")

    if item.team_id is not None:
        projects = Project.objects.filter(team_id=item.team_id)
        items = OwnItem.objects.filter(team_id=item.team_id)
    else:
        projects = Project.objects.filter(team_id__isnull=True, owner_user_id=item.owner_user_id)
        items = OwnItem.objects.filter(team_id__isnull=True, owner_user_id=item.owner_user_id)
    return (
        OwnItemPrice.objects.filter(item=item).exists()
        or OwnCompositionItem.objects.filter(code=item.code, composition__in=items).exists()
        or BudgetComposition.objects.filter(composition_id=item.code, budget__project__in=projects).exists()
        or Structure.objects.filter(code=item.code, budget__project__in=projects).exists()
        or StructureItem.objects.filter(code=item.code, structure__budget__project__in=projects).exists()
        or AsphaltComposition.objects.filter(combined=item).exists()
        or AsphaltComposition.objects.filter(acquisition=item).exists()
        or AsphaltComposition.objects.filter(transport=item).exists()
    )


def remove_combined(apps, schema_editor):
    AsphaltComposition = apps.get_model("asphalt", "AsphaltComposition")
    BudgetComposition = apps.get_model("app", "BudgetComposition")
    Structure = apps.get_model("input_values", "BudgetCompositionStructure")

    candidates = []
    for record in AsphaltComposition.objects.filter(combined__isnull=False).select_related("budget", "combined"):
        if record.budget.status == FINALIZED:
            continue
        item = record.combined
        removed = BudgetComposition.objects.filter(budget=record.budget, composition_id=item.code).delete()[0]
        Structure.objects.filter(budget=record.budget, code=item.code).delete()
        record.combined = None
        record.save(update_fields=["combined"])
        candidates.append(item)
        print(f"\n  orçamento {record.budget_id}: {item.code} ({item.description}) removida de {removed} serviço(s)")

    for item in candidates:
        if not _in_use(apps, item):
            print(f"\n  {item.code} apagada do cadastro de composições próprias")
            item.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("asphalt", "0006_aquisicao_e_transporte"),
        ("app", "0012_grupos_e_fonte_das_quantidades"),
        ("input_values", "0005_substituicao_asfaltica"),
        ("own_items", "0002_composicoes_proprias"),
    ]

    operations = [migrations.RunPython(remove_combined, migrations.RunPython.noop)]
