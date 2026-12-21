# Generated for FIT por plano de trabalho.

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0012_grupos_e_fonte_das_quantidades"),
        ("work_plans", "0001_planos_de_trabalho"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkPlanCompositionFit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("composition", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="work_plan_fit_flags",
                    to="app.budgetcomposition",
                )),
                ("plan", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="composition_fit_flags",
                    to="work_plans.workplan",
                )),
            ],
            options={
                "db_table": "work_plan_composition_fit",
                "constraints": [
                    models.UniqueConstraint(fields=("plan", "composition"), name="unique_work_plan_composition_fit"),
                ],
            },
        ),
    ]
