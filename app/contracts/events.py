"""Event schemas. An envelope carries what every event has (its id, type, time and the request that caused it); the
payload is the event's own facts. A schema that ever changes incompatibly gets a new type name (`visit.completed.v2`)
instead of changing under its consumers."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from faststream.rabbit import ExchangeType, RabbitExchange
from pydantic import AwareDatetime, BaseModel, ConfigDict

# Visits publishes every event here, its type as the routing key; a consumer binds its own queue to the types it needs.
# Declared the same way by both sides: RabbitMQ refuses a redeclaration with other arguments
VISITS_EXCHANGE = RabbitExchange("visits", type=ExchangeType.TOPIC, durable=True)


class VisitCompletedPayload(BaseModel):
    """The facts Billing needs to charge for the visit; the amount is Billing's rule, not Visits'."""

    model_config = ConfigDict(frozen=True)

    visit_id: int
    start_date_time: AwareDatetime
    end_date_time: AwareDatetime
    # Per hour. Serialized as a string, so no float ever touches it
    rate: Decimal


class VisitCompleted(BaseModel):
    model_config = ConfigDict(frozen=True)

    # Made when the outbox row is written: the consumer's de-duplication key and the AMQP message_id
    event_id: UUID
    event_type: Literal["visit.completed"] = "visit.completed"
    occurred_at: AwareDatetime
    # The request that completed the visit, bound to the consumer's log lines
    request_id: str | None
    payload: VisitCompletedPayload
