"""As origens (refinarias e distribuidoras) passam para o pricebook-engine.

As rotas guardam o id da origem no pricebook. Os ids do cadastro local não
existem lá, então as rotas gravadas são apagadas: os km precisam ser
informados de novo, depois de cadastrar as origens no admin do pricebook.
"""

from django.db import migrations, models


def delete_routes(apps, schema_editor):
    apps.get_model("asphalt", "AsphaltOriginRoute").objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("asphalt", "0001_materiais_asfalticos"),
    ]

    operations = [
        migrations.RunPython(delete_routes, migrations.RunPython.noop),
        migrations.RemoveConstraint(model_name="asphaltoriginroute", name="unique_asphalt_route"),
        migrations.RemoveField(model_name="asphaltoriginroute", name="origin"),
        migrations.AddField(
            model_name="asphaltoriginroute",
            name="origin_id",
            field=models.PositiveIntegerField(default=0),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="asphaltoriginroute",
            constraint=models.UniqueConstraint(fields=("budget", "origin_id"), name="unique_asphalt_route"),
        ),
        migrations.DeleteModel(name="AsphaltOrigin"),
    ]
