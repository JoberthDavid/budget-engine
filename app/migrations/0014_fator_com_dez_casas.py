from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0013_fit_em_tabela_propria"),
    ]

    operations = [
        migrations.AlterField(
            model_name="budgetcomposition",
            name="factor",
            field=models.DecimalField(max_digits=24, decimal_places=10),
        ),
    ]
