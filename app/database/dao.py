from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import Base


class BaseDAO:
    """One session, one transaction: what every module's DAO shares. A module's DAO adds its own queries, over its own
    tables only: Visits' DAO never sees Billing's and back."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def add(self, instance: Base) -> None:
        self.session.add(instance)

    async def flush(self) -> None:
        await self.session.flush()

    async def refresh(self, instance: Base) -> None:
        await self.session.refresh(instance)

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()
