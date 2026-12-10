from datetime import UTC, datetime

from sqlalchemy import DateTime, Dialect
from sqlalchemy.types import TypeDecorator


class UtcDateTime(TypeDecorator[datetime]):
    """A timestamptz that takes aware datetimes only and reads them back in UTC.

    A naive datetime would be read in whatever zone the session or the container happens to have, which is how times
    drift by an hour. It is refused instead.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:  # noqa: ARG002
        if value is None:
            return None

        if value.tzinfo is None or value.utcoffset() is None:
            msg = f"Naive datetime {value!r}: the database keeps UTC, give it a time zone"
            raise ValueError(msg)

        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:  # noqa: ARG002
        if value is None:
            return None

        return value.astimezone(UTC)
