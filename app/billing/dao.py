import uuid
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.billing.models import BillingRecord, BillingStatus, ProcessedEvent
from app.database import BaseDAO


class BillingDAO(BaseDAO):
    """Billing's queries: its own schema's tables only."""

    async def mark_processed(self, event_id: uuid.UUID, event_type: str) -> bool:
        """Puts the event into the inbox; False when it was there already (a redelivery)."""
        statement = (
            insert(ProcessedEvent)
            .values(event_id=event_id, event_type=event_type)
            .on_conflict_do_nothing(index_elements=[ProcessedEvent.event_id])
            .returning(ProcessedEvent.event_id)
        )

        result = await self.session.execute(statement)
        return result.scalar_one_or_none() is not None

    async def create_record(self, *, visit_id: int, amount: Decimal) -> int | None:
        """A new active record; None when the visit has one already (the partial unique index decides)."""
        statement = (
            insert(BillingRecord)
            .values(visit_id=visit_id, amount=amount, status=BillingStatus.CREATED)
            # The predicate literally: Postgres matches it to the partial index only as a constant, not a parameter
            .on_conflict_do_nothing(index_elements=[BillingRecord.visit_id], index_where=text("status = 'created'"))
            .returning(BillingRecord.id)
        )

        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def list_records(self, *, visit_id: int | None = None) -> list[BillingRecord]:
        statement = select(BillingRecord).order_by(BillingRecord.id)

        if visit_id is not None:
            statement = statement.where(BillingRecord.visit_id == visit_id)

        result = await self.session.execute(statement)
        return list(result.scalars())
