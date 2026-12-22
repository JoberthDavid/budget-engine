from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("asphalt", "0007_remover_fornecimento_e_transporte"),
    ]

    operations = [
        migrations.AddField(
            model_name="asphaltbudgetconfig",
            name="material_products",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
