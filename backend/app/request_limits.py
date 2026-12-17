"""Bound multipart requests before FastAPI parses and spools them."""

from starlette.datastructures import Headers
from starlette.formparsers import MultiPartException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class ConversionBodyLimit:
    """Reject oversized conversion bodies, including chunked uploads."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"] != "/api/convert"
        ):
            await self.app(scope, receive, send)
            return

        rejection = JSONResponse({"detail": "Request body too large."}, status_code=413)
        length = Headers(scope=scope).get("content-length")
        if length is not None:
            try:
                declared_size = int(length)
            except ValueError:
                declared_size = -1
            if declared_size < 0:
                await JSONResponse(
                    {"detail": "Invalid Content-Length."}, status_code=400
                )(scope, receive, send)
                return
            if declared_size > self.max_bytes:
                await rejection(scope, receive, send)
                return

        received_size = 0
        exceeded = False

        async def limited_receive() -> Message:
            nonlocal received_size, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received_size += len(message.get("body", b""))
                if received_size > self.max_bytes:
                    exceeded = True
                    # Raising the parser's exception type ensures older Starlette
                    # versions also close any temporary files on this error.
                    raise MultiPartException("Request body too large.")
            return message

        async def limited_send(message: Message) -> None:
            if not exceeded:
                await send(message)
            elif message["type"] == "http.response.start":
                # Starlette maps multipart parsing errors to 400. Return the
                # more precise 413 for this particular limit violation.
                await rejection(scope, receive, send)

        await self.app(scope, limited_receive, limited_send)
