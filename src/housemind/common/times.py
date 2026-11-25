"""Time conventions shared by every service: UTC everywhere, local time only for the calendar (T1, T4)."""

from datetime import UTC, datetime

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def utc_text(ts):
    """The form times are stored in: ISO 8601 in UTC, to the second, so that text order is time order."""
    return ts.astimezone(UTC).isoformat(timespec="seconds")


def floor(ts, step):
    """Start of the interval of length ``step`` that contains ``ts`` (T2)."""
    return EPOCH + ((ts - EPOCH) // step) * step
