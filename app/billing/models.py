import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import CheckConstraint, Identity, Index, Numeric, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

SCHEMA = "billing"


class BillingStatus(StrEnum):
    CREATED = "created"
    REVERSED = "reversed"


class BillingRecord(Base):
    __tablename__ = "billing_records"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount_not_negative"),
        # Only one active billing record per visit: the database's last word, whatever the code above it does.
        # A reversed record frees the visit for a new one
        Index(
            "uq_billing_records_active_visit_id",
            "visit_id",
            unique=True,
            postgresql_where=text("status = 'created'"),
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    # Visits' id, not a foreign key: the visits table is another module's
    visit_id: Mapped[int]
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[BillingStatus]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProcessedEvent(Base):
    """The inbox: every event Billing has handled, written in the transaction that handled it. A redelivered event
    finds its id here and changes nothing."""

    __tablename__ = "inbox"
    __table_args__ = ({"schema": SCHEMA},)

    event_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(Text)
    processed_at: Mapped[datetime] = mapped_column(server_default=func.now())
