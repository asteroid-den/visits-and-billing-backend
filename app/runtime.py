from dataclasses import dataclass
from typing import cast

from fastapi import FastAPI

from app.config import Settings
from app.database import DatabaseManager


@dataclass(frozen=True)
class Runtime:
    """What the lifespan opened; read only by dependencies.py."""

    settings: Settings
    database: DatabaseManager


def runtime(app: FastAPI) -> Runtime:
    return cast("Runtime", app.state.runtime)
