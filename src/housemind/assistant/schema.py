"""Database schema of the assistant service, as numbered migrations (D-25, D-29)."""

from housemind.common.store import HISTORY

MIGRATIONS = [
    # Spending per month, to stop the assistant at the limit set in the options (RNF-06).
    """
    CREATE TABLE llm_spend (
        month TEXT PRIMARY KEY,
        requests INTEGER NOT NULL DEFAULT 0,
        tokens INTEGER NOT NULL DEFAULT 0,
        cost_eur REAL NOT NULL DEFAULT 0
    );
    """,
    # 1.0.0: which version of HouseMind applied each migration (HOUSE-125).
    HISTORY,
]
