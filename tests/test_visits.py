import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.exc import StatementError

from app.database import DatabaseManager
from app.visits.models import Visit, VisitStatus
from tests.helpers import create_visit, outbox_rows, visit_body


async def test_create_and_get(api: AsyncClient) -> None:
    created = await api.post("/api/visits", json=visit_body(rate="20.5", status="scheduled"))
    fetched = await api.get(f"/api/visits/{created.json()['id']}")

    assert created.status_code == 201
    assert fetched.status_code == 200
    assert fetched.json() == created.json()
    assert fetched.json()["rate"] == "20.50"
    assert fetched.json()["status"] == "scheduled"


async def test_times_come_back_in_utc(api: AsyncClient) -> None:
    visit_id = await create_visit(api, start_date_time="2026-12-10T11:00:00+02:00")

    response = await api.get(f"/api/visits/{visit_id}")

    assert response.json()["start_date_time"] == "2026-12-10T09:00:00Z"


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"start_date_time": "2026-12-10T09:00:00"}, "start_date_time"),
        ({"end_date_time": "2026-12-10T08:00:00Z"}, None),
        ({"rate": "-1"}, "rate"),
        ({"rate": "10.005"}, "rate"),
        ({"status": "done"}, "status"),
    ],
    ids=["naive time", "ends before start", "negative rate", "fractions of a cent", "unknown status"],
)
async def test_create_refuses_bad_visits(api: AsyncClient, values: dict[str, str], field: str | None) -> None:
    response = await api.post("/api/visits", json=visit_body(**values))

    assert response.status_code == 422
    assert response.json()["error_type"] == "bad_request"

    if field is not None:
        assert response.json()["details"][0]["loc"] == ["body", field]


async def test_get_unknown_visit(api: AsyncClient) -> None:
    response = await api.get("/api/visits/404")

    assert response.status_code == 404
    assert response.json() == {"error_type": "visit_not_found", "visit_id": 404}


async def test_complete_in_progress_writes_the_event(
    api: AsyncClient,
    database: DatabaseManager,
) -> None:
    visit_id = await create_visit(api, start_date_time="2026-12-10T09:00:00Z", rate="20.00")

    response = await api.post(f"/api/visits/{visit_id}/complete", headers={"X-Request-ID": "req-1"})

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    [row] = await outbox_rows(database)
    assert row.event_type == "visit.completed"
    assert row.request_id == "req-1"
    assert row.published_at is None
    assert row.attempts == 0
    assert row.payload == {
        "visit_id": visit_id,
        "start_date_time": "2026-12-10T09:00:00Z",
        "end_date_time": "2026-12-10T10:30:00Z",
        "rate": "20.00",
    }


@pytest.mark.parametrize("status", [s for s in VisitStatus if s != VisitStatus.IN_PROGRESS])
async def test_complete_from_other_statuses_is_refused(
    api: AsyncClient,
    database: DatabaseManager,
    status: VisitStatus,
) -> None:
    visit_id = await create_visit(api, status=status)

    response = await api.post(f"/api/visits/{visit_id}/complete")

    assert response.status_code == 409
    assert response.json() == {"error_type": "visit_not_completable", "visit_id": visit_id, "status": status}
    assert await outbox_rows(database) == []


async def test_complete_unknown_visit(api: AsyncClient) -> None:
    response = await api.post("/api/visits/404/complete")

    assert response.status_code == 404
    assert response.json() == {"error_type": "visit_not_found", "visit_id": 404}


async def test_two_concurrent_completes(api: AsyncClient, database: DatabaseManager) -> None:
    """Each request has its own session and connection; the row lock makes the second wait for the first's commit."""
    visit_id = await create_visit(api)

    responses = await asyncio.gather(
        api.post(f"/api/visits/{visit_id}/complete"),
        api.post(f"/api/visits/{visit_id}/complete"),
    )

    assert sorted(response.status_code for response in responses) == [200, 409]
    assert len(await outbox_rows(database)) == 1


async def test_many_concurrent_completes(api: AsyncClient, database: DatabaseManager) -> None:
    visit_id = await create_visit(api)

    responses = await asyncio.gather(*(api.post(f"/api/visits/{visit_id}/complete") for _ in range(5)))

    assert sorted(response.status_code for response in responses) == [200, 409, 409, 409, 409]
    assert len(await outbox_rows(database)) == 1


async def test_the_database_refuses_naive_times(database: DatabaseManager) -> None:
    """Below the API's validation: a naive datetime never reaches a timestamptz, whoever writes it."""
    visit = Visit(
        start_date_time=datetime(2026, 12, 10, 9),  # noqa: DTZ001 - the point of the test
        end_date_time=datetime(2026, 12, 10, 10, tzinfo=UTC),
        description="Naive",
        rate=Decimal("1.00"),
        status=VisitStatus.SCHEDULED,
    )

    async with database.session() as session:
        session.add(visit)

        with pytest.raises(StatementError, match="Naive datetime"):
            await session.flush()
