"""One Alembic environment over both modules' schemas. Migrations run as their own step (compose `migrate`), never
from the app."""

import asyncio
from logging.config import fileConfig
from typing import Any, Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy.engine import Connection

from app.billing import models as billing_models
from app.config import Settings
from app.database import Base, DatabaseManager
from app.database.types import UtcDateTime
from app.visits import models as visits_models

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Importing the models puts their tables in the metadata
assert billing_models  # noqa: S101
assert visits_models  # noqa: S101
target_metadata = Base.metadata


def include_name(name: str | None, type_: str, parent_names: Any) -> bool:  # noqa: ANN401, ARG001
    # The modules' schemas come from the metadata; `public` (the default schema, None, once more under its own name)
    # holds only Alembic's version table, which would otherwise show up as a table to drop
    return not (type_ == "schema" and name == "public")


def render_item(type_: str, obj: Any, autogen_context: AutogenContext) -> str | Literal[False]:  # noqa: ANN401, ARG001
    # Migrations must not import app code that later changes: UtcDateTime is written down as the column it stores
    if type_ == "type" and isinstance(obj, UtcDateTime):
        return "sa.DateTime(timezone=True)"

    return False


def url() -> str:
    database_url = config.get_main_option("sqlalchemy.url")

    if database_url:
        return database_url

    return Settings().database_url.get_secret_value()


def configure(**kwargs: Any) -> None:  # noqa: ANN401
    context.configure(
        target_metadata=target_metadata,
        include_schemas=True,
        include_name=include_name,
        render_item=render_item,
        # A changed default shows up in `alembic check` like any other difference
        compare_server_default=True,
        **kwargs,
    )


def run_migrations_offline() -> None:
    configure(url=url(), literal_binds=True)

    with context.begin_transaction():
        context.run_migrations()


def run_in(connection: Connection) -> None:
    configure(connection=connection)

    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    database = DatabaseManager(url())

    async with database.engine.connect() as connection:
        await connection.run_sync(run_in)

    await database.dispose()


if context.is_offline_mode():
    run_migrations_offline()

else:
    asyncio.run(run_migrations_online())
