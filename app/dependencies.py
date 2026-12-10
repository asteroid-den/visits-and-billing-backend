"""What routes get from the process, through Runtime (read only here). A module's own DAO comes from its
dependencies.py, opened over `Database`.

An alias is named after what it gives; `Current…` where that would clash with a class (`CurrentDAO`). The module refers
to the classes through their modules (`config.Settings`)."""

from typing import Annotated

from fastapi import Depends, Request

from app import config, database, runtime


def get_runtime(request: Request) -> runtime.Runtime:
    return runtime.runtime(request.app)


Runtime = Annotated[runtime.Runtime, Depends(get_runtime)]


def get_app_settings(rt: Runtime) -> config.Settings:
    return rt.settings


def get_database(rt: Runtime) -> database.DatabaseManager:
    return rt.database


def get_request_id(request: Request) -> str:
    # Set by RequestContextMiddleware for every request
    return request.state.request_id


Settings = Annotated[config.Settings, Depends(get_app_settings)]
Database = Annotated[database.DatabaseManager, Depends(get_database)]
RequestId = Annotated[str, Depends(get_request_id)]
