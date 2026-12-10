import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import billing, errors, health, visits
from app.billing import consumer
from app.broker import create_broker, keep_starting
from app.config import Settings, get_settings
from app.database import DatabaseManager
from app.logs import setup_logging
from app.middlewares import RequestContextMiddleware
from app.runtime import Runtime
from app.visits.outbox import OutboxRelay, broker_publisher

type Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


async def handle_api_error(request: Request, exc: Exception) -> JSONResponse:  # noqa: ARG001
    assert isinstance(exc, errors.ApiError)  # noqa: S101 - registered for ApiError only
    return JSONResponse(status_code=exc.CODE, content=exc.body())


async def handle_http_error(request: Request, exc: Exception) -> JSONResponse:  # noqa: ARG001
    # Starlette's own: an unknown path or method, in the API's format instead of {"detail": ...}
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101 - registered for StarletteHTTPException only
    known: dict[int, errors.ApiError] = {404: errors.RouteNotFound(), 405: errors.UnsupportedMethod()}
    error = known.get(exc.status_code)
    content = error.body() if error is not None else {"error_type": "http_error"}
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:  # noqa: ARG001
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - registered for RequestValidationError only
    details = [errors.ErrorDetail(loc=list(item["loc"]), msg=item["msg"]) for item in exc.errors()]
    error = errors.BadRequest(details=details)
    return JSONResponse(status_code=error.CODE, content=error.body())


def create_api(settings: Settings, lifespan: Lifespan | None = None) -> FastAPI:
    """The routes and the error contract, without the lifespan's connections: tests put their own Runtime in."""
    docs = settings.docs_enabled
    app = FastAPI(
        title="Visits and Billing",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.add_middleware(RequestContextMiddleware)

    # One handler for every error of ours, the status from its class; anything else becomes a 500 in
    # RequestContextMiddleware, which knows the request_id
    app.add_exception_handler(errors.ApiError, handle_api_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)

    app.include_router(health.router)
    app.include_router(visits.router)
    app.include_router(billing.router)
    return app


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        database = DatabaseManager(settings.database_url.get_secret_value())
        broker = create_broker(settings)
        consumer.register(broker, database, settings)
        relay = OutboxRelay(
            database,
            broker_publisher(broker, settings.outbox_publish_timeout),
            settings,
        )
        app.state.runtime = Runtime(settings=settings, database=database)

        # In the background: the routes answer while RabbitMQ is still down, the outbox keeps what they write
        tasks = (
            asyncio.create_task(
                keep_starting(broker, settings.broker_connect_retry, queues=[consumer.DEAD_LETTER_QUEUE]),
                name="broker",
            ),
            asyncio.create_task(relay.run(), name="outbox relay"),
        )

        try:
            yield

        finally:
            for task in tasks:
                task.cancel()

            await asyncio.gather(*tasks, return_exceptions=True)
            await broker.stop()
            await database.dispose()

    return create_api(settings, lifespan)


def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_format)
    # log_config=None keeps the logging set up above; the request middleware logs instead of the access log
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    run()
