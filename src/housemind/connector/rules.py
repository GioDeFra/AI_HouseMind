"""Value rules of the data contract (Confluence page 10, docs/data-contract/readings.odcs.yaml).

The limits depend on the kind of quantity, never on the name of the sensor (Q3), and only rule out what is
physically impossible, not what is unusual (Q4). A value that breaks a rule becomes missing (Q1); the raw
reading is kept as it arrived (Q7).
"""

import math

from housemind.common.config import Kind

# Roles where a negative power has a meaning: the sign tells the direction of the flow (Q3).
SIGNED_ROLES = {"grid_import", "grid_export", "battery", "pv"}

AIR_TEMPERATURE_C = (-50.0, 60.0)
HUMIDITY_PERCENT = (0.0, 100.0)


def broken_rule(kind, role, value):
    """Id of the rule ``value`` breaks for a sensor of this kind and role, or None if it is valid."""
    if value is None:
        return None
    if not math.isfinite(value):
        return "Q1"
    if kind == Kind.POWER and role not in SIGNED_ROLES and value < 0:
        return "Q3"
    if kind == Kind.TEMPERATURE and not AIR_TEMPERATURE_C[0] <= value <= AIR_TEMPERATURE_C[1]:
        return "Q3"
    if kind == Kind.HUMIDITY and not HUMIDITY_PERCENT[0] <= value <= HUMIDITY_PERCENT[1]:
        return "Q3"
    return None
