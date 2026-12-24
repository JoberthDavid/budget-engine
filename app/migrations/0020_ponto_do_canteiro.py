from django.db import migrations, models


def copy_points(apps, schema_editor):
    """O ponto do canteiro passa a ser um só: o da obra nos asfálticos ou,
    sem ele, o local do NER vinculado."""
    Budget = apps.get_model("app", "Budget")
    AsphaltBudgetConfig = apps.get_model("asphalt", "AsphaltBudgetConfig")
    BudgetMowingWorkload = apps.get_model("ner", "BudgetMowingWorkload")
    points = {}
    for workload in BudgetMowingWorkload.objects.select_related("location"):
        points[workload.budget_id] = (workload.location.latitude, workload.location.longitude)
    for config in AsphaltBudgetConfig.objects.exclude(destination_latitude=None).exclude(destination_longitude=None):
        points[config.budget_id] = (config.destination_latitude, config.destination_longitude)
    for budget_id, (latitude, longitude) in points.items():
        Budget.objects.filter(pk=budget_id).update(site_latitude=latitude, site_longitude=longitude)


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0019_cp_informado"),
        ("asphalt", "0011_hipotese_de_icms"),
        ("ner", "0003_estacoes_no_pricebook"),
    ]

    operations = [
        migrations.AddField(
            model_name="budget",
            name="site_latitude",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True),
        ),
        migrations.AddField(
            model_name="budget",
            name="site_longitude",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True),
        ),
        migrations.RunPython(copy_points, migrations.RunPython.noop),
    ]
