import django.db.models.deletion
from django.db import migrations, models


def preencher_codigo_dos_projetos(apps, schema_editor):
    """Projetos que já existem recebem o código P<id>."""
    Project = apps.get_model("app", "Project")

    for project in Project.objects.filter(code__isnull=True):
        project.code = f"P{project.pk}"
        project.save(update_fields=["code"])


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0002_initial"),
        ("bdi", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="code",
            field=models.CharField(max_length=50, null=True),
        ),
        migrations.RunPython(
            preencher_codigo_dos_projetos,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="project",
            name="code",
            field=models.CharField(max_length=50, unique=True),
        ),
        migrations.AddField(
            model_name="budget",
            name="description",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AlterField(
            model_name="budgetcomposition",
            name="budget_bdi",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="compositions",
                to="bdi.budgetbdi",
            ),
        ),
    ]
