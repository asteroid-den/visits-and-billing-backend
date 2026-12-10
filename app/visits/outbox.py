"""The outbox relay: publishes the events the routes wrote to the outbox, and keeps retrying the ones the broker did not
take. Safe with several replicas: each takes its rows `FOR UPDATE SKIP LOCKED`, so no row goes out from two at once."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog
from faststream.rabbit import RabbitBroker

from app.config import Settings
from app.contracts import VISITS_EXCHANGE
from app.database import DatabaseManager
from app.visits.dao import VisitsDAO
from app.visits.models import OutboxEvent

logger = structlog.stdlib.get_logger(__name__)

# Sends one event and returns once the broker confirmed it; raises if it did not
type Publish = Callable[[OutboxEvent], Awaitable[None]]

# What is kept of a failure in the row: enough to tell a timeout from a refused connection
LAST_ERROR_LENGTH = 500


def broker_publisher(broker: RabbitBroker, timeout: float) -> Publish:
    async def publish(event: OutboxEvent) -> None:
        # The channel has publisher confirms on: the call returns once RabbitMQ has the message, persistent, in a
        # queue. The timeout covers a broker that is reconnecting and would hold the call forever
        async with asyncio.timeout(timeout):
            await broker.publish(
                event.envelope(),
                exchange=VISITS_EXCHANGE,
                routing_key=event.event_type,
                message_id=str(event.event_id),
                persist=True,
            )

    return publish


def retry_delay(attempts: int, settings: Settings) -> timedelta:
    seconds = min(settings.outbox_retry_cap, settings.outbox_retry_base * 2 ** (attempts - 1))
    return timedelta(seconds=seconds)


class OutboxRelay:
    def __init__(
        self,
        database: DatabaseManager,
        publish: Publish,
        settings: Settings,
    ) -> None:
        self.database = database
        self.publish = publish
        self.settings = settings

    async def run(self) -> None:
        """Forever: publish what is due, then sleep if nothing more is waiting."""
        logger.info("outbox relay started")

        while True:
            try:
                published = await self.publish_due()

            # The database being down must not end the relay: it tries again on the next poll
            except Exception:
                logger.exception("outbox relay failed")
                published = 0

            # A full batch means more may be waiting: take the next one at once
            if published < self.settings.outbox_batch_size:
                await asyncio.sleep(self.settings.outbox_poll_interval)

    async def publish_due(self) -> int:
        """One batch of due rows, in id order; returns how many were published. The rows stay locked until the
        transaction ends, after the broker's confirms: a relay that dies midway leaves them unpublished, to go out
        again (Billing's inbox takes care of the duplicate)."""
        published = 0

        async with self.database.session() as session:
            dao = VisitsDAO(session)
            events = await dao.lock_due_events(now=datetime.now(UTC), limit=self.settings.outbox_batch_size)

            for event in events:
                log = logger.bind(event_id=str(event.event_id), event_type=event.event_type)

                try:
                    await self.publish(event)

                # Whatever the reason (broker down, a timeout, a nack), the row waits and goes out again later
                except Exception as exc:  # noqa: BLE001
                    event.attempts += 1
                    event.last_error = repr(exc)[:LAST_ERROR_LENGTH]
                    event.next_attempt_at = datetime.now(UTC) + retry_delay(event.attempts, self.settings)
                    log.warning("event not published", attempts=event.attempts, error=event.last_error)
                    # The broker is most likely down for the rest too: they wait for the next poll
                    break

                event.published_at = datetime.now(UTC)
                published += 1
                log.info("event published", attempts=event.attempts + 1)

            # After the confirms: what the broker took is marked, what it did not waits for its next attempt
            await dao.commit()

        return published
