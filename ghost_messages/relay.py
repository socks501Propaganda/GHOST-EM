from collections.abc import Awaitable, Callable
from uuid import UUID

Deliver = Callable[[UUID, bytes], Awaitable[None]]
MAX_FRAME_BYTES = 32 * 1024


class LiveRelay:
    """Route opaque frames between authenticated live connections."""

    def __init__(self):
        self._connections: dict[UUID, Deliver] = {}

    def connect(self, device: UUID, deliver: Deliver):
        self._connections[device] = deliver

    def disconnect(self, device: UUID, deliver: Deliver):
        if self._connections.get(device) is deliver:
            del self._connections[device]

    async def forward(
        self, sender: UUID, source: Deliver, recipient: UUID, ciphertext: bytes,
    ) -> bool:
        if self._connections.get(sender) is not source:
            raise PermissionError("The sending connection is no longer active.")
        if not isinstance(ciphertext, bytes) or not 0 < len(ciphertext) <= MAX_FRAME_BYTES:
            raise ValueError("Invalid frame.")
        destination = self._connections.get(recipient)
        if destination is None:
            return False
        try:
            await destination(sender, ciphertext)
        except OSError:
            self.disconnect(recipient, destination)
            return False
        return True
