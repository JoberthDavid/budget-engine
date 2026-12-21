from django.db import migrations, models
import django.db.models.deletion


def migrate_fit_selections(apps, schema_editor):
    BudgetComposition = apps.get_model("app", "BudgetComposition")
    WorkPlanCompositionFit = apps.get_model("work_plans", "WorkPlanCompositionFit")
    BudgetCompositionFit = apps.get_model("fit", "BudgetCompositionFit")
    selected_ids = set(BudgetComposition.objects.filter(fit_applies=True).values_list("pk", flat=True))
    selected_ids.update(WorkPlanCompositionFit.objects.values_list("composition_id", flat=True))
    BudgetCompositionFit.objects.bulk_create(
        BudgetCompositionFit(composition_id=pk, applies=True) for pk in selected_ids
    )


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0012_grupos_e_fonte_das_quantidades"),
        ("fit", "0002_fit_por_composicao"),
        ("work_plans", "0002_fit_por_plano"),
    ]
    operations = [
        migrations.CreateModel(
            name="BudgetCompositionFit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("applies", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("composition", models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="fit_configuration",
                    to="app.budgetcomposition",
                )),
            ],
            options={"db_table": "budget_composition_fits"},
        ),
        migrations.RunPython(migrate_fit_selections, migrations.RunPython.noop),
    ]
