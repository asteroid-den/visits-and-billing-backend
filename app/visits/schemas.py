from datetime import datetime
from decimal import Decimal
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.visits.models import VisitStatus

# NUMERIC(12, 2) in the database
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class VisitCreate(BaseModel):
    # Naive times are refused: a visit happens at one instant everywhere
    start_date_time: AwareDatetime
    end_date_time: AwareDatetime
    description: str = Field(max_length=2000)
    rate: Money
    # Nothing in the API moves a visit between statuses except completing it, so a demo creates it where it needs it
    status: VisitStatus = VisitStatus.SCHEDULED

    @model_validator(mode="after")
    def ends_after_start(self) -> Self:
        if self.end_date_time <= self.start_date_time:
            msg = "end_date_time must be after start_date_time"
            raise ValueError(msg)

        return self


class VisitResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    start_date_time: datetime
    end_date_time: datetime
    description: str
    rate: Decimal
    status: VisitStatus
