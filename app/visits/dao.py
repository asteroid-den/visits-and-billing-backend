from datetime import datetime

from sqlalchemy import select

from app.database import BaseDAO
from app.visits.models import OutboxEvent, Visit


class VisitsDAO(BaseDAO):
    """Visits' queries: its own schema's tables only."""

    async def get_visit(self, visit_id: int, *, for_update: bool = False) -> Visit | None:
        statement = select(Visit).where(Visit.id == visit_id)

        if for_update:
            statement = statement.with_for_update()

        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def lock_due_events(self, *, now: datetime, limit: int) -> list[OutboxEvent]:
        """Unpublished events whose time has come, oldest first, locked until the transaction ends. SKIP LOCKED: rows
        another relay holds are left to it."""
        statement = (
            select(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None), OutboxEvent.next_attempt_at <= now)
            .order_by(OutboxEvent.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )

        result = await self.session.execute(statement)
        return list(result.scalars())
