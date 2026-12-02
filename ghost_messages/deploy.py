from django.core.management import call_command
from django.db import connection, transaction


def migrate_messaging_storage():
    # Serialize migration across overlapping Render releases.
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [426635219])
        call_command("migrate", "ghost_messages", interactive=False, verbosity=0)
