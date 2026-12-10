from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.billing.models import BillingStatus


class BillingRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    visit_id: int
    amount: Decimal
    status: BillingStatus
    created_at: datetime
