import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from fastapi import FastAPI
from faststream.rabbit import RabbitBroker
from sqlalchemy import func, select

from app.billing import consumer
from app.config import Settings
from app.contracts import VisitCompleted, VisitCompletedPayload
from app.database import DatabaseManager
from app.main import create_api
from app.runtime import Runtime
from app.visits.models import OutboxEvent


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def make_app(database: DatabaseManager, app_settings: Settings) -> FastAPI:
    """The routes without the lifespan: no broker, no relay, the test's own database."""
    app = create_api(app_settings)
    app.state.runtime = Runtime(settings=app_settings, database=database)
    return app


@asynccontextmanager
async def api_client(app: FastAPI) -> AsyncGenerator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://app.test") as client:
        yield client


def visit_body(**values: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "start_date_time": "2026-12-10T09:00:00Z",
        "end_date_time": "2026-12-10T10:30:00Z",
        "description": "Morning visit",
        "rate": "20.00",
        "status": "in_progress",
    }
    return body | values


async def create_visit(api: httpx.AsyncClient, **values: object) -> int:
    response = await api.post("/api/visits", json=visit_body(**values))
    assert response.status_code == 201, response.text
    return response.json()["id"]


def visit_payload(
    rate: str = "20.00",
    duration: timedelta = timedelta(minutes=90),
    visit_id: int = 1,
) -> VisitCompletedPayload:
    start = datetime(2026, 12, 10, 9, tzinfo=UTC)
    return VisitCompletedPayload(
        visit_id=visit_id,
        start_date_time=start,
        end_date_time=start + duration,
        rate=Decimal(rate),
    )


def visit_completed(visit_id: int = 1) -> VisitCompleted:
    payload = visit_payload(visit_id=visit_id)
    return VisitCompleted(event_id=uuid.uuid4(), occurred_at=datetime.now(UTC), request_id="test", payload=payload)


def billing_broker(database: DatabaseManager) -> RabbitBroker:
    """A broker with Billing's consumer on it, for FastStream's in-memory TestRabbitBroker."""
    broker = RabbitBroker()
    consumer.register(broker, database, settings())
    return broker


async def outbox_rows(database: DatabaseManager) -> list[OutboxEvent]:
    statement = select(OutboxEvent).order_by(OutboxEvent.id)

    async with database.session() as session:
        result = await session.execute(statement)

        return list(result.scalars())


async def count(database: DatabaseManager, model: type[Any]) -> int:
    statement = select(func.count()).select_from(model)

    async with database.session() as session:
        result = await session.execute(statement)

        return result.scalar_one()
