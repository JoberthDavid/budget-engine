import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Composições asfálticas: "Aquisição de" e "Transporte de" como
    principais independentes. A auxiliar de transporte vira transport e a
    antiga principal (material + transporte) fica em combined."""

    dependencies = [
        ("asphalt", "0005_composicoes_asfalticas"),
        ("own_items", "0002_composicoes_proprias"),
    ]

    operations = [
        migrations.RenameField("asphaltcomposition", "auxiliary", "transport"),
        migrations.RenameField("asphaltcomposition", "main", "combined"),
        migrations.AlterField(
            model_name="asphaltcomposition",
            name="transport",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="own_items.ownitem",
            ),
        ),
        migrations.AlterField(
            model_name="asphaltcomposition",
            name="combined",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="own_items.ownitem",
            ),
        ),
        migrations.AddField(
            model_name="asphaltcomposition",
            name="acquisition",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="own_items.ownitem",
            ),
        ),
        migrations.AlterField(
            model_name="asphaltcomposition",
            name="origin_id",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
