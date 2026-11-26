"""Plan of the home battery for the next 24 hours, as a linear program solved with HiGHS (D-19).

This is the first, smallest piece of the optimizer of the study: the battery alone, against the
forecasts of consumption and solar production. The heat pump, the water heater and the appliances of the
study's optimizer join it in later milestones.

Safety comes first (RNF-07). The battery never goes outside its capacity, reserve and power limits, whatever
the forecasts say. Missing or unreadable forecasts give no plan at all (the battery stays as it is), and a
solution that breaks a limit is thrown away for the same safe plan. Drawing more than the contracted power
is allowed only as a last resort, at a high penalty, so that a plan always exists.
"""

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linprog

EFFICIENCY = 0.95  # each way
RESERVE = 0.10  # share of capacity always kept (rule of the home, D-37)
OVER_CONTRACT_EUR_KWH = 10.0
TOLERANCE = 1e-6


@dataclass
class Plan:
    """A plan and its cost; the cost counts the change of the stored energy, at the value it will have later."""

    charge_kw: list[float]
    discharge_kw: list[float]
    grid_kw: list[float]  # positive when buying, negative when selling
    soc_kwh: list[float]  # at the end of each hour
    cost_eur: float
    cost_without_eur: float
    fallback: bool
    reason: str = ""
    violations: list[str] = field(default_factory=list)

    @property
    def saving_eur(self):
        return self.cost_without_eur - self.cost_eur


def cost_of(net_kw, buy, sell):
    net = np.asarray(net_kw, dtype=float)
    return float(np.sum(np.asarray(buy) * np.maximum(net, 0) - sell * np.maximum(-net, 0)))


def idle(load_kw, pv_kw, buy, sell, soc0, reason):
    """The safe plan: the battery does nothing."""
    hours = len(buy)
    net = [load - pv for load, pv in zip(load_kw, pv_kw, strict=True)] if load_kw else [0.0] * hours
    cost = cost_of(net, buy, sell) if load_kw else 0.0
    return Plan([0.0] * hours, [0.0] * hours, net, [soc0] * hours, cost, cost, True, reason)


def readable(values, hours):
    return values is not None and len(values) == hours and all(v is not None and np.isfinite(v) for v in values)


def check(plan, battery, soc_min, contracted_kw):
    """Limits the plan breaks, if any: it must be empty for the plan to be used."""
    problems = []
    c, d, soc = map(np.asarray, (plan.charge_kw, plan.discharge_kw, plan.soc_kwh))
    if np.any(c < -TOLERANCE) or np.any(c > battery.max_charge_kw + TOLERANCE):
        problems.append("charge power")
    if np.any(d < -TOLERANCE) or np.any(d > battery.max_discharge_kw + TOLERANCE):
        problems.append("discharge power")
    if np.any(soc < soc_min - 1e-4) or np.any(soc > battery.capacity_kwh + 1e-4):
        problems.append("state of charge")
    return problems


def plan_battery(load_kw, pv_kw, buy, sell, battery, soc0_kwh, contracted_kw=None, reserve=RESERVE):
    """Hourly plan for the next len(buy) hours; every input in kW, prices in EUR/kWh.

    ``reserve`` is the share of the capacity always kept, from the rules of the home (D-37).
    """
    hours = len(buy)
    if battery is None:
        return idle(load_kw if readable(load_kw, hours) else None, pv_kw or [0.0] * hours, buy, sell, 0.0, "no battery")
    soc_min = min(max(reserve, 0.0), 1.0) * battery.capacity_kwh
    soc0 = min(max(soc0_kwh, soc_min), battery.capacity_kwh)
    pv_kw = pv_kw if pv_kw is not None else [0.0] * hours
    if not readable(load_kw, hours) or not readable(pv_kw, hours):
        return idle(None, pv_kw, buy, sell, soc0, "forecasts missing")
    load = np.maximum(np.asarray(load_kw, dtype=float), 0.0)
    pv = np.maximum(np.asarray(pv_kw, dtype=float), 0.0)

    # variables, hour by hour: charge, discharge, grid import, grid export, state of charge, import over contract
    n = 6 * hours
    c, d, g, e, s, over = (slice(k * hours, (k + 1) * hours) for k in range(6))
    cost = np.zeros(n)
    cost[g] = buy
    cost[e] = -sell
    cost[over] = OVER_CONTRACT_EUR_KWH
    # energy left at the end is worth what it will save later; without this the plan would empty the battery
    # every day and count the energy already stored as a saving
    stored_value = EFFICIENCY * float(np.mean(buy))
    cost[s.start + hours - 1] = -stored_value
    a_eq, b_eq = [], []
    for t in range(hours):
        row = np.zeros(n)  # import - export - charge + discharge = load - pv
        row[g.start + t], row[e.start + t], row[c.start + t], row[d.start + t] = 1, -1, -1, 1
        a_eq.append(row)
        b_eq.append(load[t] - pv[t])
        row = np.zeros(n)  # soc[t] - soc[t-1] - eff * charge + discharge / eff = 0
        row[s.start + t], row[c.start + t], row[d.start + t] = 1, -EFFICIENCY, 1 / EFFICIENCY
        if t > 0:
            row[s.start + t - 1] = -1
        a_eq.append(row)
        b_eq.append(soc0 if t == 0 else 0.0)
    a_ub, b_ub = [], []
    if contracted_kw:
        for t in range(hours):
            row = np.zeros(n)  # import - over <= contracted power
            row[g.start + t], row[over.start + t] = 1, -1
            a_ub.append(row)
            b_ub.append(contracted_kw)
    bounds = (
        [(0, battery.max_charge_kw)] * hours
        + [(0, battery.max_discharge_kw)] * hours
        + [(0, None)] * hours
        + [(0, None)] * hours
        + [(soc_min, battery.capacity_kwh)] * hours
        + [(0, None)] * hours
    )
    result = linprog(cost, A_ub=a_ub or None, b_ub=b_ub or None, A_eq=a_eq, b_eq=b_eq, bounds=bounds, method="highs")
    if result.status != 0:
        return idle(load, pv, buy, sell, soc0, f"solver: {result.message}")
    x = result.x
    plan = Plan(
        charge_kw=x[c].tolist(),
        discharge_kw=x[d].tolist(),
        grid_kw=(x[g] - x[e]).tolist(),
        soc_kwh=x[s].tolist(),
        cost_eur=cost_of(x[g] - x[e], buy, sell) - stored_value * (x[s][-1] - soc0),
        cost_without_eur=cost_of(load - pv, buy, sell),
        fallback=False,
    )
    plan.violations = check(plan, battery, soc_min, contracted_kw)
    if plan.violations:
        return idle(load, pv, buy, sell, soc0, "limits broken: " + ", ".join(plan.violations))
    return plan
