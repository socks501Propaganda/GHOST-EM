from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def restrict_data_api(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        model = apps.get_model("rf_surveys", "ManualWigleImport")
        table = schema_editor.quote_name(model._meta.db_table)
        schema_editor.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [
        ("rf_surveys", "0002_remove_duplicate_receptions"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ManualWigleImport",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("csv_text", models.TextField()),
                ("owner", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.RunPython(restrict_data_api, migrations.RunPython.noop),
    ]
