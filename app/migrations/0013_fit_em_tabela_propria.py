from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0012_grupos_e_fonte_das_quantidades"),
        ("fit", "0003_composicao_fit_compartilhado"),
    ]
    operations = [
        migrations.RemoveField(model_name="budgetcomposition", name="fit_applies"),
    ]
