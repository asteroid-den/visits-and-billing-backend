import logging
import sys
from typing import Literal

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

type LogFormat = Literal["console", "json"]


def drop_color_message(logger: WrappedLogger, method_name: str, event_dict: EventDict) -> EventDict:  # noqa: ARG001
    # uvicorn passes a copy of its message with terminal colors in the extra fields
    event_dict.pop("color_message", None)
    return event_dict


def setup_logging(level: str, log_format: LogFormat) -> None:
    """One format for everything: our own lines (structlog) and those of uvicorn, FastStream and aio-pika (logging)."""
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.ExtraAdder(),
        drop_color_message,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    renderer: list[Processor]

    if log_format == "json":
        renderer = [structlog.processors.dict_tracebacks, structlog.processors.JSONRenderer()]

    else:
        # No colors when the output is not a terminal: `docker logs` would show the escape codes
        renderer = [structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())]

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *renderer],
        ),
    )

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    # uvicorn and FastStream install handlers of their own: their lines go through the root's instead
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "faststream"):
        library_logger = logging.getLogger(name)
        library_logger.handlers.clear()
        library_logger.propagate = True

    # The request middleware logs every request, with its request_id
    logging.getLogger("uvicorn.access").disabled = True

    # The AMQP client logs every reconnection attempt and frame detail; the relay and the broker task log their own
    for name in ("aio_pika", "aiormq", "httpx"):
        logging.getLogger(name).setLevel(logging.WARNING)
