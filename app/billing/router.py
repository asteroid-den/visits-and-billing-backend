from fastapi import APIRouter

from app import errors
from app.billing.dependencies import CurrentDAO
from app.billing.schemas import BillingRecordResponse

router = APIRouter(prefix="/api/billing", tags=["billing"])


@router.get("/records", responses=errors.error_responses())
async def list_records(dao: CurrentDAO, visit_id: int | None = None) -> list[BillingRecordResponse]:
    """Billing records, oldest first; `visit_id` narrows them to one visit."""
    records = await dao.list_records(visit_id=visit_id)

    return [BillingRecordResponse.model_validate(record) for record in records]
