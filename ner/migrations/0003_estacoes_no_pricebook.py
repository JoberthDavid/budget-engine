"""As estações pluviométricas passam para o pricebook-engine.

O cálculo guarda a cópia dos dados de cada estação (snapshots); a
estação passa a ser identificada pelo código.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ner", "0002_alter_mowingworkloadcalculation_nerp_and_more"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="mowingworkloadcalculationstation",
            name="unique_calculation_station",
        ),
        migrations.RemoveField(
            model_name="mowingworkloadcalculationstation",
            name="station",
        ),
        migrations.AddConstraint(
            model_name="mowingworkloadcalculationstation",
            constraint=models.UniqueConstraint(
                fields=("calculation", "station_code_snapshot"),
                name="unique_calculation_station",
            ),
        ),
        migrations.DeleteModel(
            name="PluviometricStation",
        ),
    ]
