import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0006_servico_de_transporte_gerado"),
    ]

    operations = [
        migrations.AddField(
            model_name="budgetcomposition",
            name="transport_parent",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="transport_compositions",
                to="app.budgetcomposition",
            ),
        ),
    ]
