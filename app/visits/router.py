import uuid
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, status

from app import errors
from app.contracts import VisitCompleted, VisitCompletedPayload
from app.dependencies import RequestId
from app.visits.dependencies import CurrentDAO
from app.visits.errors import VisitNotCompletable, VisitNotFound
from app.visits.models import OutboxEvent, Visit, VisitStatus
from app.visits.schemas import VisitCreate, VisitResponse

router = APIRouter(prefix="/api/visits", tags=["visits"])
logger = structlog.stdlib.get_logger(__name__)


@router.post("", status_code=status.HTTP_201_CREATED, responses=errors.error_responses())
async def create_visit(body: VisitCreate, dao: CurrentDAO) -> VisitResponse:
    visit = Visit(**body.model_dump())

    dao.add(visit)
    await dao.flush()
    # What the database stored (the rate to the cent, the times in UTC), not what the request said
    await dao.refresh(visit)

    return VisitResponse.model_validate(visit)


@router.get("/{visit_id}", responses=errors.error_responses(VisitNotFound))
async def get_visit(visit_id: int, dao: CurrentDAO) -> VisitResponse:
    visit = await dao.get_visit(visit_id)

    if visit is None:
        raise VisitNotFound(visit_id=visit_id)

    return VisitResponse.model_validate(visit)


@router.post("/{visit_id}/complete", responses=errors.error_responses(VisitNotFound, VisitNotCompletable))
async def complete_visit(visit_id: int, dao: CurrentDAO, request_id: RequestId) -> VisitResponse:
    """Completes a visit in progress and records `visit.completed` in the same transaction; Billing makes the visit's
    billing record once the event reaches it."""
    # The row lock settles concurrent completes: the second one waits here and then sees `completed`
    visit = await dao.get_visit(visit_id, for_update=True)

    if visit is None:
        raise VisitNotFound(visit_id=visit_id)

    if visit.status != VisitStatus.IN_PROGRESS:
        raise VisitNotCompletable(visit_id=visit_id, status=visit.status)

    event = VisitCompleted(
        event_id=uuid.uuid4(),
        occurred_at=datetime.now(UTC),
        request_id=request_id,
        payload=VisitCompletedPayload(
            visit_id=visit.id,
            start_date_time=visit.start_date_time,
            end_date_time=visit.end_date_time,
            rate=visit.rate,
        ),
    )

    outbox_row = OutboxEvent(
        event_id=event.event_id,
        event_type=event.event_type,
        occurred_at=event.occurred_at,
        request_id=event.request_id,
        payload=event.payload.model_dump(mode="json"),
    )

    # One transaction (CurrentDAO commits it): the visit is completed if and only if its event is in the outbox
    visit.status = VisitStatus.COMPLETED
    dao.add(outbox_row)
    await dao.flush()

    logger.info("visit completed", visit_id=visit_id, event_id=str(event.event_id))

    return VisitResponse.model_validate(visit)
