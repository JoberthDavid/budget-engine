import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

UFS = [
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA",
    "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip


def km():
    return models.DecimalField(
        decimal_places=3,
        default=0,
        max_digits=12,
        validators=[django.core.validators.MinValueValidator(0)],
    )


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("app", "0008_remove_servicos_de_transporte_antigos"),
        ("bdi", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="AsphaltOrigin",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=200, verbose_name="Nome")),
                ("municipality", models.CharField(max_length=120, verbose_name="Município")),
                ("uf", models.CharField(choices=[(uf, uf) for uf in UFS], max_length=2, verbose_name="UF")),
                (
                    "material_codes",
                    models.JSONField(
                        blank=True,
                        default=list,
                        help_text='Códigos SICRO, por exemplo ["M0104", "M1946"]. Vazio: fornece todos os materiais asfálticos.',
                        verbose_name="Materiais SICRO fornecidos",
                    ),
                ),
                ("active", models.BooleanField(default=True, verbose_name="Ativa")),
                ("notes", models.TextField(blank=True, default="", verbose_name="Observações")),
            ],
            options={
                "verbose_name": "Origem de materiais asfálticos",
                "verbose_name_plural": "Origens de materiais asfálticos",
                "db_table": "asphalt_origins",
                "ordering": ["uf", "municipality", "name"],
            },
        ),
        migrations.CreateModel(
            name="AsphaltBudgetConfig",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("adjustment_index_id", models.PositiveIntegerField(blank=True, null=True)),
                ("destination", models.CharField(blank=True, default="", max_length=200)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "budget",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE, related_name="asphalt_config", to="app.budget"
                    ),
                ),
                (
                    "budget_bdi",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="bdi.budgetbdi",
                    ),
                ),
            ],
            options={"db_table": "asphalt_budget_configs"},
        ),
        migrations.CreateModel(
            name="AsphaltOriginRoute",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("km_ln", km()),
                ("km_rp", km()),
                ("km_pv", km()),
                ("km_fo", km()),
                (
                    "budget",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="asphalt_routes", to="app.budget"
                    ),
                ),
                (
                    "origin",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="routes", to="asphalt.asphaltorigin"
                    ),
                ),
            ],
            options={
                "db_table": "asphalt_origin_routes",
                "constraints": [models.UniqueConstraint(fields=("budget", "origin"), name="unique_asphalt_route")],
            },
        ),
    ]
