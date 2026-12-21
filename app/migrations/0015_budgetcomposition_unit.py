from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0014_fator_com_dez_casas"),
    ]

    operations = [
        migrations.AddField(
            model_name="budgetcomposition",
            name="unit",
            field=models.CharField(blank=True, default="", max_length=50),
        ),
    ]
