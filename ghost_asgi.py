"""ASGI entry point for running the opt-in messaging pilot."""
import importlib

from django.core.asgi import get_asgi_application


importlib.import_module("GHOST-EM")
http = get_asgi_application()

from ghost_messages.socket_transport import websocket


async def application(scope, receive, send):
    if scope["type"] == "websocket":
        await websocket(scope, receive, send)
    else:
        await http(scope, receive, send)
