import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from faststream.rabbit import RabbitBroker, TestRabbitBroker
from httpx import AsyncClient

from app.billing.models import BillingRecord
from app.database import DatabaseManager
from app.visits.models import OutboxEvent
from app.visits.outbox import OutboxRelay, Publish, broker_publisher, retry_delay
from tests.helpers import billing_broker, count, create_visit, outbox_rows, settings


class FlakyPublisher:
    """A broker that can be taken down: while down every publish fails, as a refused connection would."""

    def __init__(self, publish: Publish) -> None:
        self.publish = publish
        self.down = False
        self.calls = 0

    async def __call__(self, event: OutboxEvent) -> None:
        self.calls += 1

        if self.down:
            msg = "connection refused"
            raise ConnectionRefusedError(msg)

        await self.publish(event)


async def accept(event: OutboxEvent) -> None:
    """A broker that takes everything."""


async def make_due(database: DatabaseManager) -> None:
    """Skips the backoff wait, as time passing would."""
    async with database.session() as session:
        for row in await outbox_rows(database):
            row.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.merge(row)

        await session.commit()


async def complete_visits(api: AsyncClient, number: int) -> None:
    for _ in range(number):
        visit_id = await create_visit(api)
        response = await api.post(f"/api/visits/{visit_id}/complete")
        assert response.status_code == 200


@pytest.mark.parametrize(("attempts", "seconds"), [(1, 1), (2, 2), (3, 4), (6, 32), (7, 60), (50, 60)])
def test_retry_delay_doubles_up_to_the_cap(attempts: int, seconds: int) -> None:
    delay = retry_delay(attempts, settings(outbox_retry_base=1, outbox_retry_cap=60))

    assert delay == timedelta(seconds=seconds)


async def test_completed_visit_gets_billed(api: AsyncClient, database: DatabaseManager) -> None:
    """The whole way: the route's outbox row, the relay, the broker, Billing's consumer."""
    visit_id = await create_visit(api, rate="20.00")
    await api.post(f"/api/visits/{visit_id}/complete")

    async with TestRabbitBroker(billing_broker(database)) as broker:
        relay = OutboxRelay(database, broker_publisher(broker, timeout=5), settings())
        published = await relay.publish_due()

    [row] = await outbox_rows(database)
    assert published == 1
    assert row.published_at is not None
    response = await api.get("/api/billing/records", params={"visit_id": visit_id})
    assert [record["amount"] for record in response.json()] == ["30.00"]


async def test_broker_down_then_back(api: AsyncClient, database: DatabaseManager) -> None:
    visit_id = await create_visit(api)
    await api.post(f"/api/visits/{visit_id}/complete")

    async with TestRabbitBroker(billing_broker(database)) as broker:
        publisher = FlakyPublisher(broker_publisher(broker, timeout=5))
        relay = OutboxRelay(database, publisher, settings())
        publisher.down = True

        for attempt in (1, 2, 3):
            assert await relay.publish_due() == 0
            [row] = await outbox_rows(database)
            assert row.published_at is None
            assert row.attempts == attempt
            assert row.last_error == "ConnectionRefusedError('connection refused')"
            # Not retried before its time comes
            assert row.next_attempt_at > datetime.now(UTC)
            assert await relay.publish_due() == 0
            assert publisher.calls == attempt
            await make_due(database)

        assert await count(database, BillingRecord) == 0

        publisher.down = False
        assert await relay.publish_due() == 1
        # Published once: nothing is left to go out again
        assert await relay.publish_due() == 0

    [row] = await outbox_rows(database)
    assert row.published_at is not None
    assert row.attempts == 3
    assert await count(database, BillingRecord) == 1


async def test_a_failure_stops_the_batch(api: AsyncClient, database: DatabaseManager) -> None:
    """With the broker down the rest of the batch would fail the same way: it waits for the next poll."""
    await complete_visits(api, 3)
    publisher = FlakyPublisher(accept)
    publisher.down = True

    await OutboxRelay(database, publisher, settings()).publish_due()

    assert [row.attempts for row in await outbox_rows(database)] == [1, 0, 0]


async def test_rows_go_out_in_order_in_batches(
    api: AsyncClient,
    database: DatabaseManager,
) -> None:
    await complete_visits(api, 5)
    sent: list[int] = []

    async def publish(event: OutboxEvent) -> None:
        sent.append(event.id)

    relay = OutboxRelay(database, publish, settings(outbox_batch_size=2))

    assert [await relay.publish_due() for _ in range(4)] == [2, 2, 1, 0]
    assert sent == [1, 2, 3, 4, 5]


async def test_two_relays_never_publish_a_row_twice(
    api: AsyncClient,
    database: DatabaseManager,
) -> None:
    """Replicas: the second relay skips the rows the first holds locked while it waits for the broker."""
    await complete_visits(api, 4)
    sent: list[int] = []

    async def slow_publish(event: OutboxEvent) -> None:
        await asyncio.sleep(0.05)
        sent.append(event.id)

    relays = [OutboxRelay(database, slow_publish, settings(outbox_batch_size=2)) for _ in range(2)]

    results = await asyncio.gather(*(relay.publish_due() for relay in relays))

    assert sorted(results) == [2, 2]
    assert sorted(sent) == [1, 2, 3, 4]


async def test_unroutable_message_is_not_marked_published(
    api: AsyncClient,
    database: DatabaseManager,
) -> None:
    """No queue bound for the event (Billing's not declared yet): the broker returns it, the row waits."""
    visit_id = await create_visit(api)
    await api.post(f"/api/visits/{visit_id}/complete")

    async with TestRabbitBroker(RabbitBroker()) as broker:
        await OutboxRelay(database, broker_publisher(broker, timeout=5), settings()).publish_due()

    [row] = await outbox_rows(database)
    assert row.published_at is None
    assert row.attempts == 1


async def test_the_relay_loop_publishes_without_being_asked(
    api: AsyncClient,
    database: DatabaseManager,
) -> None:
    await complete_visits(api, 1)
    relay = OutboxRelay(database, accept, settings(outbox_poll_interval=0.01))
    task = asyncio.create_task(relay.run())

    try:
        async with asyncio.timeout(5):
            # The relay commits on its own: the database is the only place to see it
            while (await outbox_rows(database))[0].published_at is None:  # noqa: ASYNC110
                await asyncio.sleep(0.01)

    finally:
        task.cancel()
