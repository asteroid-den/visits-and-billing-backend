import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import errors

logger = structlog.stdlib.get_logger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"

# A caller's id is kept only when it is safe to put into the logs as is
VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
# The container's HEALTHCHECK calls it every 30 s: logged only at debug level unless it fails
QUIET_PATHS = frozenset({"/health"})


class RequestContextMiddleware:
    """Plain ASGI rather than BaseHTTPMiddleware: that one runs the endpoint in another task, so context variables bound
    here and exceptions raised below would not behave as they do everywhere else.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER)
        request_id = incoming if incoming and VALID_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        # request.state.request_id: the events a request causes carry it to the consumer's log lines
        scope.setdefault("state", {})["request_id"] = request_id

        status_code = 500
        response_started = False
        started = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started

            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_started = True
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)

            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)

        # Here rather than in an exception handler: Starlette runs the one for Exception outside every middleware,
        # where the request_id is already unbound and the response would go out without it
        except Exception:
            logger.exception("unhandled error")

            # Halfway through a response there is nothing left to replace
            if response_started:
                raise

            error = errors.InternalError(request_id=request_id)
            response = JSONResponse(status_code=error.CODE, content=error.body())
            await response(scope, receive, send_with_request_id)

        finally:
            quiet = scope["path"] in QUIET_PATHS and status_code < 400  # noqa: PLR2004
            # The path only: the query string is the caller's
            (logger.debug if quiet else logger.info)(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
            structlog.contextvars.clear_contextvars()
