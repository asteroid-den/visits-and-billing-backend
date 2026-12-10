import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.billing import models as billing_models
from app.database import Base, DatabaseManager
from app.visits import models as visits_models
from tests.helpers import api_client, make_app, settings

# compose.test.yaml's database unless the environment names another one (CI does)
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+asyncpg://visits:visits@127.0.0.1:55440/visits_test")
ROOT = Path(__file__).resolve().parent.parent

# Imported for their tables: TRUNCATE below lists them from the metadata
assert billing_models
assert visits_models


def migrate(url: str) -> None:
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
async def migrated_database() -> AsyncIterator[DatabaseManager]:
    database = DatabaseManager(DATABASE_URL)

    try:
        async with database.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    # OSError: nothing listens there; SQLAlchemyError: a server that refuses us (wrong password, no such database)
    except (OSError, SQLAlchemyError) as exc:
        await database.dispose()

        # CI sets REQUIRE_POSTGRES: there a missing database is a failure, not a reason to skip
        if os.environ.get("REQUIRE_POSTGRES") == "1":
            pytest.fail(f"PostgreSQL is required (REQUIRE_POSTGRES=1) but not available at DATABASE_URL: {exc}")

        pytest.skip(f"No PostgreSQL at DATABASE_URL ({exc}); start compose.test.yaml")

    # The schema comes from the migrations, not from the models: the tests run on what production runs.
    # env.py runs its own event loop, so the upgrade goes to a thread
    await asyncio.to_thread(migrate, DATABASE_URL)
    yield database
    await database.dispose()


@pytest.fixture
async def database(migrated_database: DatabaseManager) -> DatabaseManager:
    """On an empty database."""
    tables = ", ".join(table.fullname for table in Base.metadata.sorted_tables)

    async with migrated_database.engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY"))

    return migrated_database


@pytest.fixture
async def api(database: DatabaseManager) -> AsyncIterator[AsyncClient]:
    async with api_client(make_app(database, settings())) as client:
        yield client
