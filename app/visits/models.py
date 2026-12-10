import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, Identity, Index, Numeric, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

SCHEMA = "visits"


class VisitStatus(StrEnum):
    SCHEDULED = "scheduled"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELED = "canceled"
    MISSED = "missed"


class Visit(Base):
    __tablename__ = "visits"
    __table_args__ = (
        CheckConstraint("end_date_time > start_date_time", name="ends_after_start"),
        CheckConstraint("rate >= 0", name="rate_not_negative"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    start_date_time: Mapped[datetime]
    end_date_time: Mapped[datetime]
    description: Mapped[str] = mapped_column(Text)
    # Per hour
    rate: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[VisitStatus]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OutboxEvent(Base):
    """An event written in the transaction that caused it; the relay publishes it to the broker afterwards."""

    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        # What the relay asks for on every poll: unpublished rows that are due
        Index("ix_outbox_unpublished", "next_attempt_at", postgresql_where=text("published_at IS NULL")),
        {"schema": SCHEMA},
    )

    # The publishing order
    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    event_type: Mapped[str] = mapped_column(Text)
    occurred_at: Mapped[datetime]
    request_id: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # NULL until the broker confirmed it
    published_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_error: Mapped[str | None] = mapped_column(Text)

    def envelope(self) -> dict[str, Any]:
        """The message as it goes to the broker, in the shape of app.contracts' envelopes."""
        return {
            "event_id": str(self.event_id),
            "event_type": self.event_type,
            "occurred_at": self.occurred_at.isoformat(),
            "request_id": self.request_id,
            "payload": self.payload,
        }
