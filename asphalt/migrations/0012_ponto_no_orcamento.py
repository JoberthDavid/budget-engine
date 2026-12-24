from django.db import migrations


class Migration(migrations.Migration):
    """As coordenadas da obra foram para o orçamento (app 0020)."""

    dependencies = [
        ("asphalt", "0011_hipotese_de_icms"),
        ("app", "0020_ponto_do_canteiro"),
    ]

    operations = [
        migrations.RemoveField(model_name="asphaltbudgetconfig", name="destination_latitude"),
        migrations.RemoveField(model_name="asphaltbudgetconfig", name="destination_longitude"),
    ]
