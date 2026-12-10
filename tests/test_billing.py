from datetime import timedelta
from decimal import Decimal

import pytest
from faststream.rabbit import RabbitBroker, TestRabbitBroker
from httpx import AsyncClient
from sqlalchemy.exc import IntegrityError

from app.billing.consumer import visit_amount
from app.billing.models import BillingRecord, BillingStatus, ProcessedEvent
from app.contracts import VISITS_EXCHANGE, VisitCompleted
from app.database import DatabaseManager
from tests.helpers import billing_broker, count, visit_completed, visit_payload


async def deliver(broker: RabbitBroker, event: VisitCompleted) -> None:
    await broker.publish(
        event.model_dump(mode="json"),
        exchange=VISITS_EXCHANGE,
        routing_key=event.event_type,
        message_id=str(event.event_id),
    )


@pytest.mark.parametrize(
    ("rate", "duration", "amount"),
    [
        ("20.00", timedelta(minutes=90), "30.00"),
        ("20.50", timedelta(minutes=80), "27.33"),
        # 10 × 0.0005 h = 0.005: exactly half a cent, rounded up
        ("10.00", timedelta(seconds=1.8), "0.01"),
        # A float would make 0.1 + 0.2 h a hair under 0.3: exact Decimal arithmetic gets 0.30 × 15 = 4.50
        ("15.00", timedelta(minutes=18), "4.50"),
        ("33.33", timedelta(minutes=20), "11.11"),
        ("0.00", timedelta(hours=3), "0.00"),
        ("99.99", timedelta(hours=24), "2399.76"),
    ],
)
def test_amount(rate: str, duration: timedelta, amount: str) -> None:
    result = visit_amount(visit_payload(rate=rate, duration=duration))

    assert result == Decimal(amount)
    assert result.as_tuple().exponent == -2


async def test_event_creates_a_record(api: AsyncClient, database: DatabaseManager) -> None:
    event = visit_completed(visit_id=7)

    async with TestRabbitBroker(billing_broker(database)) as broker:
        await deliver(broker, event)

    response = await api.get("/api/billing/records", params={"visit_id": 7})
    assert response.status_code == 200
    [record] = response.json()
    assert record["visit_id"] == 7
    assert record["amount"] == "30.00"
    assert record["status"] == "created"


async def test_the_same_event_twice_makes_one_record(database: DatabaseManager) -> None:
    event = visit_completed()

    async with TestRabbitBroker(billing_broker(database)) as broker:
        await deliver(broker, event)
        await deliver(broker, event)

    assert await count(database, BillingRecord) == 1
    assert await count(database, ProcessedEvent) == 1


async def test_two_events_for_one_visit_make_one_record(database: DatabaseManager) -> None:
    """Visits' row lock makes this impossible; if it ever happened, the partial unique index still says no."""
    async with TestRabbitBroker(billing_broker(database)) as broker:
        await deliver(broker, visit_completed(visit_id=1))
        await deliver(broker, visit_completed(visit_id=1))

    assert await count(database, BillingRecord) == 1
    assert await count(database, ProcessedEvent) == 2


async def test_a_failed_handling_leaves_nothing_behind(database: DatabaseManager) -> None:
    """The inbox row and the record share a transaction: a failure rolls both back, and the redelivery bills it."""
    event = visit_completed()
    bad_event = event.model_copy(update={"payload": visit_payload(rate="-1.00")})

    async with TestRabbitBroker(billing_broker(database)) as broker:
        # The amount breaks the CHECK: the handler raises, the message would be nacked
        with pytest.raises(IntegrityError):
            await deliver(broker, bad_event)

        assert await count(database, ProcessedEvent) == 0

        await deliver(broker, event)

    assert await count(database, BillingRecord) == 1


async def test_one_active_record_per_visit(database: DatabaseManager) -> None:
    async with database.session() as session:
        session.add(BillingRecord(visit_id=1, amount=Decimal("1.00"), status=BillingStatus.CREATED))
        session.add(BillingRecord(visit_id=1, amount=Decimal("1.00"), status=BillingStatus.CREATED))

        with pytest.raises(IntegrityError, match="uq_billing_records_active_visit_id"):
            await session.commit()


async def test_a_reversed_record_frees_the_visit(database: DatabaseManager) -> None:
    async with database.session() as session:
        session.add(BillingRecord(visit_id=1, amount=Decimal("1.00"), status=BillingStatus.REVERSED))
        session.add(BillingRecord(visit_id=1, amount=Decimal("1.00"), status=BillingStatus.CREATED))
        await session.commit()

    assert await count(database, BillingRecord) == 2


async def test_records_filter_by_visit(api: AsyncClient, database: DatabaseManager) -> None:
    async with TestRabbitBroker(billing_broker(database)) as broker:
        await deliver(broker, visit_completed(visit_id=1))
        await deliver(broker, visit_completed(visit_id=2))

    every = await api.get("/api/billing/records")
    one = await api.get("/api/billing/records", params={"visit_id": 2})
    none = await api.get("/api/billing/records", params={"visit_id": 3})

    assert [record["visit_id"] for record in every.json()] == [1, 2]
    assert [record["visit_id"] for record in one.json()] == [2]
    assert none.json() == []
