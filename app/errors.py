"""Every error the API answers with: `{"error_type": "<snake_case>", ...fields}` and its status. Success is told by the
2xx status alone.

The status comes from the base class: a concrete error subclasses the status it answers with (`VisitNotFound` is a
`NotFound`) and adds its TYPE and fields. The modules keep their own concrete errors next to their code; the statuses
and the API's own errors live here, under both."""

import functools
import operator
from dataclasses import dataclass, fields, is_dataclass
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, TypeAdapter, create_model


class ApiError(Exception):
    CODE: ClassVar[int]
    TYPE: ClassVar[str]

    def body(self) -> dict[str, Any]:
        error_fields = TypeAdapter(type(self)).dump_python(self, mode="json") if is_dataclass(self) else {}
        return {"error_type": self.TYPE, **error_fields}


# Statuses: no CODE by default, so an error that forgets to pick one fails its test instead of answering a guess


class NotFound(ApiError):
    CODE = 404


class MethodNotAllowed(ApiError):
    CODE = 405


class Conflict(ApiError):
    CODE = 409


class UnprocessableContent(ApiError):
    CODE = 422


class InternalServerError(ApiError):
    CODE = 500


# The API's own


@dataclass
class ErrorDetail:
    """One validation problem: where in the request, and what."""

    loc: list[str | int]
    msg: str


@dataclass
class RouteNotFound(NotFound):
    TYPE = "route_not_found"


@dataclass
class UnsupportedMethod(MethodNotAllowed):
    TYPE = "method_not_allowed"


@dataclass
class BadRequest(UnprocessableContent):
    """The request did not validate: 422, FastAPI's own status for it."""

    TYPE = "bad_request"
    details: list[ErrorDetail]


@dataclass
class InternalError(InternalServerError):
    TYPE = "internal_error"
    # Nothing about the cause leaves the app: the id finds the traceback in the logs
    request_id: str


# Every route may answer with these
COMMON_ERRORS: tuple[type[ApiError], ...] = (BadRequest, InternalError)


@functools.cache
def error_model(error: type[ApiError]) -> type[BaseModel]:
    error_fields: dict[str, Any] = {"error_type": (Literal[error.TYPE], error.TYPE)}

    if is_dataclass(error):
        for field in fields(error):
            error_fields[field.name] = (field.type, ...)

    name = error.__name__ if error.__name__.endswith("Error") else f"{error.__name__}Error"
    return create_model(name, **error_fields)


def error_responses(*errors: type[ApiError]) -> dict[int | str, dict[str, Any]]:
    """A route's `responses=`: the errors it can answer with, grouped by status, for the OpenAPI schema."""
    by_status: dict[int, list[type[BaseModel]]] = {}

    for error in (*errors, *COMMON_ERRORS):
        models = by_status.setdefault(error.CODE, [])

        if error_model(error) not in models:
            models.append(error_model(error))

    return {
        status: {"model": functools.reduce(operator.or_, models), "description": " | ".join(m.__name__ for m in models)}
        for status, models in sorted(by_status.items())
    }
