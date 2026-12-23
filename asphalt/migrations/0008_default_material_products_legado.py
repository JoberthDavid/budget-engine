"""Corrige a coluna JSON legada no schema de produção.

Versões antigas deixaram material_products em asphalt_budget_configs.
O campo saiu do modelo e da cadeia de migrations, mas a coluna ainda
existe em alguns bancos como NOT NULL. Ao criar a configuração atual,
PostgreSQL exige um valor para ela. Mantemos o valor histórico padrão
(vetor vazio) sem reintroduzir o campo no modelo.
"""

from django.db import migrations


TABLE = "asphalt_budget_configs"
COLUMN = "material_products"


def ensure_legacy_json_default(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT data_type
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = %s
              AND column_name = %s
            """,
            [TABLE, COLUMN],
        )
        row = cursor.fetchone()

    # Bancos criados apenas com a cadeia atual não têm a coluna legada.
    if row is None:
        return

    data_type = row[0]
    if data_type not in {"json", "jsonb"}:
        raise RuntimeError(
            f"{TABLE}.{COLUMN} tem tipo inesperado: {data_type}."
        )

    table = connection.ops.quote_name(TABLE)
    column = connection.ops.quote_name(COLUMN)
    schema_editor.execute(
        f"ALTER TABLE {table} ALTER COLUMN {column} "
        f"SET DEFAULT '[]'::{data_type}"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("asphalt", "0007_remover_fornecimento_e_transporte"),
    ]

    operations = [
        migrations.RunPython(
            ensure_legacy_json_default,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
