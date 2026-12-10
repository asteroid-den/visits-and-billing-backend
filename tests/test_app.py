import httpx
import pytest
from httpx import AsyncClient

from app import errors
from app.database import DatabaseManager
from app.main import create_app
from tests.helpers import api_client, make_app, settings


def concrete_errors(base: type[errors.ApiError]) -> list[type[errors.ApiError]]:
    found: list[type[errors.ApiError]] = []

    for subclass in base.__subclasses__():
        if "TYPE" in vars(subclass):
            found.append(subclass)

        found.extend(concrete_errors(subclass))

    return found


def test_every_error_has_a_status_and_a_unique_type() -> None:
    # create_app imports every module, and with them their errors
    create_app(settings())
    found = concrete_errors(errors.ApiError)
    types = [error.TYPE for error in found]

    assert {error.__name__ for error in found} >= {"VisitNotFound", "VisitNotCompletable", "InternalError"}
    assert all(isinstance(error.CODE, int) for error in found)
    assert len(types) == len(set(types))


async def test_health(api: AsyncClient) -> None:
    response = await api.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_unknown_route(api: AsyncClient) -> None:
    response = await api.get("/api/nothing")

    assert response.status_code == 404
    assert response.json() == {"error_type": "route_not_found"}


async def test_unknown_method(api: AsyncClient) -> None:
    response = await api.delete("/api/visits/1")

    assert response.status_code == 405
    assert response.json() == {"error_type": "method_not_allowed"}


async def test_bad_path_parameter(api: AsyncClient) -> None:
    response = await api.post("/api/visits/abc/complete")

    assert response.status_code == 422
    assert response.json()["error_type"] == "bad_request"
    assert response.json()["details"][0]["loc"] == ["path", "visit_id"]


async def test_request_id_kept_or_made(api: AsyncClient) -> None:
    kept = await api.get("/health", headers={"X-Request-ID": "abc-123"})
    unsafe = await api.get("/health", headers={"X-Request-ID": "a b"})

    assert kept.headers["X-Request-ID"] == "abc-123"
    assert len(unsafe.headers["X-Request-ID"]) == 32


async def test_unexpected_error_is_a_500_with_the_request_id() -> None:
    # Nothing listens on port 1: the session fails to connect
    unreachable = DatabaseManager("postgresql+asyncpg://visits:visits@127.0.0.1:1/visits")

    async with api_client(make_app(unreachable, settings())) as client:
        response = await client.get("/api/visits/1", headers={"X-Request-ID": "req-500"})

    await unreachable.dispose()
    assert response.status_code == 500
    assert response.json() == {"error_type": "internal_error", "request_id": "req-500"}


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_docs_can_be_turned_off(database: DatabaseManager, path: str) -> None:
    async with api_client(make_app(database, settings(docs_enabled=False))) as client:
        response = await client.get(path)

    assert response.status_code == 404


async def test_openapi_lists_the_errors(api: AsyncClient) -> None:
    response = await api.get("/openapi.json")

    complete = response.json()["paths"]["/api/visits/{visit_id}/complete"]["post"]["responses"]
    assert set(complete) == {"200", "404", "409", "422", "500"}


async def test_no_ok_field_in_success(api: AsyncClient) -> None:
    response = await api.get("/health")

    assert isinstance(response, httpx.Response)
    assert "ok" not in response.json()
