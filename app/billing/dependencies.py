from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends

from app.billing.dao import BillingDAO
from app.dependencies import Database


async def get_dao(database: Database) -> AsyncIterator[BillingDAO]:
    """One transaction per request: the route returns, and this commits before the response goes out
    (scope="function"). A route that raises rolls back."""
    async with database.session() as session:
        dao = BillingDAO(session)
        yield dao
        await dao.commit()


CurrentDAO = Annotated[BillingDAO, Depends(get_dao, scope="function")]
