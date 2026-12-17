import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0008_remove_servicos_de_transporte_antigos"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="owner_user_id",
            field=models.PositiveIntegerField(blank=True, db_index=True, null=True),
        ),
        migrations.AddField(
            model_name="project",
            name="owner_email",
            field=models.CharField(blank=True, default="", max_length=254),
        ),
        migrations.AddField(
            model_name="project",
            name="team_id",
            field=models.PositiveIntegerField(blank=True, db_index=True, null=True),
        ),
        migrations.CreateModel(
            name="BudgetComment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("text", models.TextField()),
                ("author_user_id", models.PositiveIntegerField(blank=True, null=True)),
                ("author_email", models.CharField(blank=True, default="", max_length=254)),
                (
                    "status",
                    models.CharField(
                        choices=[("OPEN", "Aberto"), ("ACCEPTED", "Aceito"), ("REJECTED", "Recusado")],
                        default="OPEN",
                        max_length=10,
                    ),
                ),
                ("response", models.TextField(blank=True, default="")),
                ("resolved_by_email", models.CharField(blank=True, default="", max_length=254)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "budget",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="comments", to="app.budget"
                    ),
                ),
                (
                    "budget_composition",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="comments",
                        to="app.budgetcomposition",
                    ),
                ),
                (
                    "service",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="comments",
                        to="app.budgetservice",
                    ),
                ),
            ],
            options={"db_table": "budget_comments", "ordering": ["-created_at", "-id"]},
        ),
    ]
