"""Liveness: the route, and the container's HEALTHCHECK (`python -m app.health`) that calls it."""

import sys
import urllib.request
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app import errors
from app.config import get_settings

router = APIRouter(tags=["service"])


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


@router.get("/health", responses=errors.error_responses())
async def get_health() -> HealthResponse:
    # The process answers: the database and the broker being down are what the outbox is there to ride out
    return HealthResponse()


def main() -> int:
    url = f"http://127.0.0.1:{get_settings().port}/health"

    try:
        with urllib.request.urlopen(url, timeout=4) as response:
            return 0 if response.status == 200 else 1  # noqa: PLR2004

    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
