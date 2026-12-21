from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("fit", "0003_composicao_fit_compartilhado"),
        ("work_plans", "0002_fit_por_plano"),
    ]
    operations = [migrations.DeleteModel(name="WorkPlanCompositionFit")]
