import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("app", "0015_budgetcomposition_unit")]

    operations = [
        migrations.CreateModel(
            name="Canteiro",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nature", models.CharField(choices=[("ROAD_MAINTENANCE", "Conservação rodoviária")], default="ROAD_MAINTENANCE", max_length=32)),
                ("manual_segment_length_km", models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True)),
                ("covered_land_ratio", models.DecimalField(decimal_places=4, default=0.5, max_digits=5)),
                ("feat", models.DecimalField(decimal_places=4, default=0.03, max_digits=6)),
                ("k2", models.DecimalField(decimal_places=4, default=1.11, max_digits=6)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("budget", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="canteiro", to="app.budget")),
            ],
            options={"db_table": "canteiros"},
        ),
        migrations.CreateModel(
            name="CanteiroInstallation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("catalog_installation_id", models.PositiveIntegerField()),
                ("installation_code", models.CharField(max_length=32)),
                ("installation_name", models.CharField(max_length=160)),
                ("container_code", models.CharField(max_length=32)),
                ("container_description", models.CharField(max_length=200)),
                ("unit_area_m2", models.DecimalField(decimal_places=3, max_digits=9)),
                ("quantity", models.PositiveSmallIntegerField(default=0)),
                ("position", models.PositiveSmallIntegerField(default=0)),
                ("canteiro", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="installations", to="app.canteiro")),
            ],
            options={"db_table": "canteiro_installations", "ordering": ["position", "id"]},
        ),
        migrations.AddConstraint(
            model_name="canteiroinstallation",
            constraint=models.UniqueConstraint(fields=("canteiro", "catalog_installation_id"), name="unique_canteiro_catalog_installation"),
        ),
    ]
