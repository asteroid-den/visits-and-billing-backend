"""Billing's side of `visit.completed`: one billing record per completed visit, however many times the event comes.

At-least-once delivery, effectively once: the message is acked only after the transaction that handled it committed,
and that transaction writes the event's id to the inbox, so a redelivery finds it there and changes nothing."""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import structlog
from faststream.middlewares import AckPolicy
from faststream.rabbit import QueueType, RabbitBroker, RabbitQueue

from app.billing.dao import BillingDAO
from app.config import Settings
from app.contracts import VISITS_EXCHANGE, VisitCompleted, VisitCompletedPayload
from app.database import DatabaseManager

logger = structlog.stdlib.get_logger(__name__)

CENT = Decimal("0.01")
MICROSECONDS_PER_HOUR = timedelta(hours=1) // timedelta(microseconds=1)

# Where a message that kept failing ends up, for a person to look at, instead of looping forever
DEAD_LETTER_QUEUE = RabbitQueue("billing.visit_completed.dead", durable=True)


def visit_completed_queue(settings: Settings) -> RabbitQueue:
    # Quorum: replicated and durable, and it counts deliveries, so after the limit RabbitMQ dead-letters the message
    return RabbitQueue(
        "billing.visit_completed",
        queue_type=QueueType.QUORUM,
        routing_key="visit.completed",
        arguments={
            "x-delivery-limit": settings.consumer_delivery_limit,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": DEAD_LETTER_QUEUE.name,
        },
    )


def visit_amount(payload: VisitCompletedPayload) -> Decimal:
    """rate × duration in hours, to the cent, half up. Exact: the duration is counted in whole microseconds."""
    duration = payload.end_date_time - payload.start_date_time
    hours = Decimal(duration // timedelta(microseconds=1)) / MICROSECONDS_PER_HOUR
    return (payload.rate * hours).quantize(CENT, rounding=ROUND_HALF_UP)


async def bill_visit(dao: BillingDAO, event: VisitCompleted) -> None:
    """Records the event in the inbox and creates the visit's billing record, in the caller's transaction."""
    if not await dao.mark_processed(event.event_id, event.event_type):
        logger.info("event already processed")
        return

    visit_id = event.payload.visit_id
    amount = visit_amount(event.payload)
    # A second event for an already billed visit (Visits' row lock makes it a bug, not a race) changes nothing: the
    # partial unique index is the arbiter
    record_id = await dao.create_record(visit_id=visit_id, amount=amount)

    if record_id is None:
        logger.warning("visit already billed", visit_id=visit_id)
        return

    logger.info("billing record created", visit_id=visit_id, billing_record_id=record_id, amount=str(amount))


def register(broker: RabbitBroker, database: DatabaseManager, settings: Settings) -> None:
    # NACK_ON_ERROR: a failure (the database down, say) puts the message back for redelivery; the queue's delivery
    # limit sends it to the dead-letter queue if it keeps failing
    @broker.subscriber(visit_completed_queue(settings), VISITS_EXCHANGE, ack_policy=AckPolicy.NACK_ON_ERROR)
    async def handle_visit_completed(event: VisitCompleted) -> None:
        with structlog.contextvars.bound_contextvars(request_id=event.request_id, event_id=str(event.event_id)):
            async with database.session() as session:
                dao = BillingDAO(session)
                await bill_visit(dao, event)
                # Committed before FastStream acks, which it does once this returns
                await dao.commit()
