from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends

from app.dependencies import Database
from app.visits.dao import VisitsDAO


async def get_dao(database: Database) -> AsyncIterator[VisitsDAO]:
    """One transaction per request: the route flushes and returns, and this commits before the response goes out
    (scope="function"). A route that raises rolls back."""
    async with database.session() as session:
        dao = VisitsDAO(session)
        yield dao
        await dao.commit()


CurrentDAO = Annotated[VisitsDAO, Depends(get_dao, scope="function")]
