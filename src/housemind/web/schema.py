"""Database schema of the web service, as numbered migrations (D-25, D-29)."""

from housemind.common.store import HISTORY

MIGRATIONS = [
    # No tables of its own: the web service reads everything from the other services. Since 1.0.0 only the
    # history of its migrations (HOUSE-125).
    HISTORY,
]
