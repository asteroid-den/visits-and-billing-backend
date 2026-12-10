"""The RabbitMQ broker both modules share: Visits' relay publishes through it, Billing's consumer subscribes on it."""

import asyncio
import logging
from collections.abc import Sequence

import structlog
from faststream.rabbit import Channel, RabbitBroker, RabbitQueue

from app.config import Settings

logger = structlog.stdlib.get_logger(__name__)


def create_broker(settings: Settings) -> RabbitBroker:
    return RabbitBroker(
        settings.rabbit_url.get_secret_value(),
        # Publisher confirms (FastStream's default) make a publish return only once RabbitMQ has the message.
        # on_return_raises: a message no queue is bound for comes back as an error instead of vanishing, so the
        # relay keeps it for later instead of marking it published
        # prefetch_count: the consumer holds a bounded number of unacked messages, not the whole queue
        default_channel=Channel(publisher_confirms=True, on_return_raises=True, prefetch_count=10),
        # On shutdown a handler in progress finishes (and commits, and acks) before the connection closes
        graceful_timeout=10.0,
        # FastStream's own logger, which setup_logging hands to the root's handler: one format for every line
        logger=logging.getLogger("faststream"),
    )


async def keep_starting(broker: RabbitBroker, retry_interval: float, queues: Sequence[RabbitQueue] = ()) -> None:
    """Starts the broker, retrying while RabbitMQ is unreachable: the app serves its routes meanwhile, and the outbox
    keeps the events. Once connected, aio-pika's robust connection reconnects by itself.

    `queues`: declared on start besides the subscribers' own (a dead-letter queue nobody consumes, say)."""
    while True:
        try:
            await broker.start()

            for queue in queues:
                await broker.declare_queue(queue)

        except Exception as exc:  # noqa: BLE001 - whatever the reason, the next attempt is the remedy
            logger.warning("broker unavailable", error=repr(exc), retry_in=retry_interval)
            # Leaves no half-open connection behind for the next attempt
            await broker.stop()
            await asyncio.sleep(retry_interval)

        else:
            logger.info("broker connected")
            return
