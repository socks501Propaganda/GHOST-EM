"""ASGI entry point for running the opt-in messaging pilot."""
import importlib
import os

from django.core.asgi import get_asgi_application


importlib.import_module("GHOST-EM")
http = get_asgi_application()

if os.environ.get("RENDER_EXTERNAL_HOSTNAME") and os.environ.get("DATABASE_URL"):
    from django.core.management import call_command
    from django.db import connection, transaction

    # Serialize migration across overlapping Render releases.
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [426635219])
        call_command("migrate", "ghost_messages", interactive=False, verbosity=0)

from ghost_messages.socket_transport import websocket


async def application(scope, receive, send):
    if scope["type"] == "websocket":
        await websocket(scope, receive, send)
    else:
        await http(scope, receive, send)
