import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("quotations", "0003_conversao_de_unidades"),
    ]

    operations = [
        migrations.AddField(
            model_name="budgetquotation",
            name="destination",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="budgetquotation",
            name="km_ln",
            field=models.DecimalField(
                decimal_places=3, default=0, max_digits=12,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="budgetquotation",
            name="km_rp",
            field=models.DecimalField(
                decimal_places=3, default=0, max_digits=12,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="budgetquotation",
            name="km_pv",
            field=models.DecimalField(
                decimal_places=3, default=0, max_digits=12,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="budgetquotation",
            name="km_fo",
            field=models.DecimalField(
                decimal_places=3, default=0, max_digits=12,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
    ]
