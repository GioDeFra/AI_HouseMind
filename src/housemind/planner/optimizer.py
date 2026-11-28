"""The plan of the home: a mixed-integer linear program over the next 24 hours in steps of 15 minutes.

This is the optimizer of ``notebooks/optimizer/01_optimizer.ipynb``, which now imports it: the study replays
the NIST year with it, the planner plans the home with it every hour. HiGHS solves it through
``scipy.optimize.milp``, so no extra package is needed (D-19, D-20).

Every device is optional and enters only when it is given: the battery, the water heater with its tank, the
cycles waiting to start, the dehumidifier with the humidity model and the heat pump with the thermal model of
the house. A device left out runs on its own controller and its forecast power is part of the known load.

**Energy balance** at every step: import − export = known load + heat pump + cycles + water heater +
dehumidifier + charge − discharge.

**Objective**: the bill (prices relative to the mean buying price, so the penalties keep their weight in
kWh-equivalent), a small cost on battery throughput, very large penalties for leaving the comfort bands or
running out of hot water, a small penalty per start of the heat pump and a tiny preference for starting cycles
early. The comfort level of the home (D-68) scales the penalties of temperature, humidity and hot water.

The solver gets a time limit (D-70): when it runs out, the best plan found is used if it respects every limit;
with no plan at all the caller leaves each device on its own controller.
"""

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_matrix

TIME_LIMIT_S = 60.0  # D-70
# The penalties of comfort can make the objective large: a gap of 0.01 % of it still sees a cycle moved into the sun.
GAP = 1e-4
ATTEMPTS = ((TIME_LIMIT_S, GAP),)
# How much the penalties of comfort weigh at each level the user chooses (D-68); balanced is the study's value.
COMFORT_LEVELS = {"saving": 0.3, "balanced": 1.0, "comfort": 3.0}


@dataclass(frozen=True)
class Weights:
    """Objective weights, kWh-equivalent; the study's values (optimizer/01, section 1)."""

    wear: float = 0.01  # per kWh through the battery
    band: float = 20.0  # per g/kg·h above the humidity band
    limit: float = 200.0  # per g/kg·h above the humidity limit
    cold: float = 100.0  # per kWh of hot water heat missing
    reserve: float = 5.0  # per kWh·step below the thermostat's own switch-on level
    early: float = 1e-3  # per step of delay of a cycle
    comfort: float = 10.0  # per °C·h outside the comfort band
    hp_start: float = 0.2  # per start of the heat pump
    over_contract: float = 30.0  # per kWh above the contracted power (D-50)

    def at_level(self, level):
        """The same weights with the comfort penalties scaled to ``level`` (D-68)."""
        f = COMFORT_LEVELS[level]
        return Weights(
            self.wear,
            self.band * f,
            self.limit * f,
            self.cold * f,
            self.reserve * f,
            self.early,
            self.comfort * f,
            self.hp_start,
            self.over_contract,
        )


@dataclass
class Battery:
    max_charge_kw: float
    max_discharge_kw: float
    eta: float  # efficiency each way
    soc_min: float  # kWh
    soc_max: float
    soc0: float
    floors: np.ndarray | None = None  # lowest charge at the end of each step, kWh (battery windows); a soft limit
    stored_value: float = 0.0  # worth of each kWh left at the end, so the plan does not empty it for nothing (D-50)


@dataclass
class Tank:
    """The water heater as stored heat between the bottom and the top of the tank's band, kWh."""

    kw: float  # heat pump of the tank, electric kW
    res_kw: float  # backup resistance, heat = electricity
    cop: float
    loss: float  # kWh of heat lost per step
    e_max: float
    e_set: float  # the thermostat's setpoint
    e_low: float  # the level where a plain thermostat would switch on
    heat0: float
    draw: np.ndarray  # forecast heat drawn per step, kWh
    ready_steps: list = field(default_factory=list)  # steps at whose start the tank must be at its setpoint


@dataclass
class Cycle:
    """A cycle waiting to start: one of ``options`` (steps from now), never stopped once started."""

    key: object
    profile_kw: np.ndarray
    options: np.ndarray
    after: object = None  # the key of the cycle it must follow (the dryer after its washer)


@dataclass
class HeatPump:
    """The heat pump with the thermal model of the house, one decision per hour (index i of the plan's hours)."""

    coef: np.ndarray  # thermal model (device_models.THERMAL_TERMS)
    effects: np.ndarray  # °C per hour for 1 kW, at each hour's outdoor temperature
    t_out: np.ndarray
    sun: np.ndarray
    other: np.ndarray  # occupants, hour terms and constant of each hour
    low: np.ndarray  # comfort band of each hour
    high: np.ndarray
    temp0: float
    max_kw: float
    compressor_kw: float
    standby_kw: float
    min_kw: float
    rise_kw: float
    min_on_h: int
    backup_below_c: float
    held_kw: float  # power decided for the hour under way
    running: bool
    on_hours: int


@dataclass
class Dehumidifier:
    """The dehumidifier with the humidity model, on or off for each hour."""

    coef: np.ndarray  # humidity model (device_models.HUMIDITY_TERMS)
    on_kw: np.ndarray  # power when on, each hour
    w0: float
    w_out: np.ndarray
    base: np.ndarray  # occupants, hour terms and constant of each hour, g/kg
    top: np.ndarray  # top of the humidity band, g/kg
    limit: np.ndarray  # the limit never to pass, g/kg
    low: np.ndarray  # bottom of the band: no drying below it
    held_on: bool


@dataclass
class Problem:
    step_h: float
    horizon: int  # steps
    known_load: np.ndarray  # kW the plan does not decide: forecast consumption, minus PV, plus devices left alone
    buy: np.ndarray  # weight of a kWh bought at each step (price over the mean price)
    sell: np.ndarray
    cooling: bool = False  # the heat pump cools in this plan (warm days), else it heats
    weights: Weights = field(default_factory=Weights)
    offset: int = 0  # steps since the hour began: the hourly devices hold the decision of the hour under way
    battery: Battery | None = None
    tank: Tank | None = None
    cycles: list = field(default_factory=list)
    heat_pump: HeatPump | None = None
    dehumidifier: Dehumidifier | None = None
    hp_forecast: np.ndarray | None = None  # mean kW of each hour of a heat pump left alone (humidity model)
    dehum_forecast: np.ndarray | None = None  # same for a dehumidifier left alone (thermal model)
    contracted_kw: float | None = None

    @property
    def hours(self):
        return (self.horizon + self.offset + 3) // 4


class Program:
    """A small helper around scipy's milp: variables in blocks, constraints as sparse rows."""

    def __init__(self):
        self.lb, self.ub, self.cost, self.integer = [], [], [], []
        self.rows, self.cols, self.vals, self.lo, self.hi = [], [], [], [], []

    def var(self, n, lb=0.0, ub=np.inf, cost=0.0, integer=False):
        start = len(self.lb)
        self.lb += list(np.broadcast_to(lb, n))
        self.ub += list(np.broadcast_to(ub, n))
        self.cost += list(np.broadcast_to(cost, n))
        self.integer += [int(integer)] * n
        return np.arange(start, start + n)

    def add(self, cols, vals, lo, hi):
        row = len(self.lo)
        self.rows += [row] * len(cols)
        self.cols += list(cols)
        self.vals += list(vals)
        self.lo.append(lo)
        self.hi.append(hi)

    def solve(self, attempts=ATTEMPTS):
        """The solution, or None. A hard plan can run out of time before any plan is found: each attempt is
        (time limit in seconds, relative gap), tried in order until one finds a plan."""
        a = csr_matrix((self.vals, (self.rows, self.cols)), shape=(len(self.lo), len(self.lb)))
        result = None
        for time_limit, gap in attempts:
            result = milp(
                np.array(self.cost),
                integrality=np.array(self.integer),
                bounds=Bounds(self.lb, self.ub),
                constraints=LinearConstraint(a, self.lo, self.hi),
                options={"time_limit": time_limit, "mip_rel_gap": gap, "disp": False},
            )
            if result.x is not None:
                return result.x, result
        return None, result


def cycle_options(first, last, length, quiet=None, deadline=None):
    """Start steps of a cycle from ``first`` to ``last``. ``quiet(step)`` tells the steps it may not run in and
    ``deadline`` the step by which it must have ended: both are dropped only if some start is left."""
    options = np.arange(first, last + 1)
    if quiet is not None:  # quiet hours: no start whose run touches them, unless no start is left
        allowed = [k0 for k0 in options if not any(quiet(k0 + b) for b in range(length))]
        options = np.array(allowed) if allowed else options
    if deadline is not None:  # finished by a time of day, unless no start is left
        allowed = [k0 for k0 in options if k0 + length <= deadline]
        options = np.array(allowed) if allowed else options
    return options


def build(p):
    """The program of problem ``p`` and the variables to read the plan from."""
    w, n = p.weights, p.horizon
    m = Program()
    v = {}
    v["imp"] = m.var(n, cost=p.step_h * p.buy)  # what each kWh bought costs at that step
    v["exp"] = m.var(n, cost=-p.step_h * p.sell)  # and what each kWh sold earns
    b = p.battery
    v["ch"] = m.var(n, ub=b.max_charge_kw if b else 0.0, cost=w.wear * p.step_h)
    v["dis"] = m.var(n, ub=b.max_discharge_kw if b else 0.0, cost=w.wear * p.step_h)
    soc_min, soc_max, soc0 = (b.soc_min, b.soc_max, b.soc0) if b else (0.0, 0.0, 0.0)
    eta = b.eta if b else 1.0
    soc_cost = np.zeros(n + 1)
    if b is not None and b.stored_value:
        soc_cost[n] = -b.stored_value
    v["soc"] = soc = m.var(n + 1, lb=soc_min, ub=soc_max, cost=soc_cost)
    m.add([soc[0]], [1], soc0, soc0)
    if b is not None and b.floors is not None:  # keep a charge in some hours: a soft limit, so a plan always exists
        below = m.var(n, cost=w.band)
        for k in range(n):
            if b.floors[k] > soc_min:
                m.add([soc[k + 1], below[k]], [1, 1], b.floors[k], np.inf)
    ch, dis = v["ch"], v["dis"]
    for k in range(n):
        m.add([soc[k + 1], soc[k], ch[k], dis[k]], [1, -1, -eta * p.step_h, p.step_h / eta], 0, 0)

    t = p.tank
    if t is not None:
        v["wh"] = p_wh = m.var(n, ub=t.kw)
        v["res"] = p_res = m.var(n, ub=t.res_kw)  # backup resistance, heat = electricity
        v["heat"] = heat = m.var(n + 1, ub=t.e_max)
        cold = m.var(n, cost=w.cold)
        m.add([heat[0]], [1], t.heat0, t.heat0)
        for k in range(n):  # heat[k+1] = heat[k] + COP·p·Δt − draw − loss (+ cold: heat that was missing)
            m.add(
                [heat[k + 1], heat[k], p_wh[k], p_res[k], cold[k]],
                [1, -1, -t.cop * p.step_h, -p.step_h, -1],
                -t.draw[k] - t.loss,
                -t.draw[k] - t.loss,
            )
        m.add([heat[n]], [1], min(t.e_set, t.heat0), np.inf)
        short = m.var(n, cost=w.reserve)  # below the reserve: the draw forecast is only a mean
        for k in range(n):
            m.add([heat[k + 1], short[k]], [1, 1], t.e_low, np.inf)
        if t.ready_steps:  # hot water ready at a time of day (a rule of the home): missing heat then costs as cold
            late = m.var(len(t.ready_steps), cost=w.cold)
            for k, var in zip(t.ready_steps, late, strict=True):
                m.add([heat[k], var], [1, 1], t.e_set, np.inf)

    cycle_load = [[] for _ in range(n)]
    starts = {}
    for c in p.cycles:
        s = m.var(len(c.options), ub=1, cost=w.early * (c.options - c.options[0]), integer=True)
        m.add(s, np.ones(len(s)), 1, 1)
        starts[c.key] = (s, c.options, len(c.profile_kw))
        for var, k0 in zip(s, c.options, strict=True):
            for step, kw in enumerate(c.profile_kw):
                if k0 + step < n:
                    cycle_load[k0 + step].append((var, kw))
    for c in p.cycles:  # the dryer after its washer
        if c.after in starts:
            s, options, _ = starts[c.key]
            sa, oa, length_a = starts[c.after]
            m.add(np.r_[s, sa], np.r_[options, -oa], length_a, np.inf)
    v["starts"] = starts

    hours = p.hours
    d, hp = p.dehumidifier, p.heat_pump
    on = m.var(hours, ub=1, integer=True) if d is not None else None
    v["on"] = on
    if hp is not None:
        v["hp"] = hp_kw = m.var(hours, ub=hp.max_kw)
        v["temp"] = temp = m.var(hours + 1, lb=-np.inf)
        too_cold, too_warm = m.var(hours, cost=w.comfort), m.var(hours, cost=w.comfort)
        v["too_cold"], v["too_warm"] = too_cold, too_warm
        m.add([temp[0]], [1], hp.temp0, hp.temp0)
        if p.offset:  # the heat pump is decided on the hour and held until the next one
            m.add([hp_kw[0]], [1], hp.held_kw, hp.held_kw)
        for i in range(hours):
            rhs = hp.coef[0] * hp.t_out[i] + hp.coef[1] * hp.sun[i] + hp.other[i]
            if d is not None:
                m.add(
                    [temp[i + 1], temp[i], hp_kw[i], on[i]],
                    [1, -(1 - hp.coef[0]), -hp.effects[i], -hp.coef[4] * d.on_kw[i]],
                    rhs,
                    rhs,
                )
            else:  # the dehumidifier's heat, forecast
                rhs += hp.coef[4] * (p.dehum_forecast[i] if p.dehum_forecast is not None else 0.0)
                m.add([temp[i + 1], temp[i], hp_kw[i]], [1, -(1 - hp.coef[0]), -hp.effects[i]], rhs, rhs)
            m.add([temp[i + 1], too_cold[i]], [1, 1], hp.low[i], np.inf)
            m.add([temp[i + 1], too_warm[i]], [1, -1], -np.inf, hp.high[i])
        v["running"] = running = m.var(hours, ub=1, integer=True)
        begins = m.var(hours, ub=1, cost=w.hp_start)
        if p.offset:  # held until the next hour
            m.add([running[0]], [1], float(hp.running), float(hp.running))
        elif hp.running and hp.on_hours < hp.min_on_h:
            m.add([running[0]], [1], 1, 1)
        for i in range(hours):
            top_kw = hp.max_kw if hp.t_out[i] < hp.backup_below_c else hp.compressor_kw
            if p.offset and i == 0:
                top_kw = max(top_kw, hp.held_kw)
            m.add([hp_kw[i], running[i]], [1, -(hp.min_kw - hp.standby_kw)], hp.standby_kw, np.inf)
            m.add([hp_kw[i], running[i]], [1, -(top_kw - hp.standby_kw)], -np.inf, hp.standby_kw)
            if i == 0:
                m.add([running[0], begins[0]], [1, -1], -np.inf, float(hp.running))
                m.add([hp_kw[0]], [1], -np.inf, hp.held_kw + hp.rise_kw)
            else:
                m.add([running[i], running[i - 1], begins[i]], [1, -1, -1], -np.inf, 0)
                m.add([hp_kw[i], hp_kw[i - 1]], [1, -1], -np.inf, hp.rise_kw)
            for j in range(i + 1, min(i + hp.min_on_h, hours)):
                m.add([running[j], begins[i]], [1, -1], 0, np.inf)

    if d is not None:
        v["w"] = wv = m.var(hours + 1, lb=0)
        over = m.var(hours, cost=w.band)
        beyond = m.var(hours, cost=w.limit)
        m.add([wv[0]], [1], d.w0, d.w0)
        if p.offset:  # so is the dehumidifier
            m.add([on[0]], [1], float(d.held_on), float(d.held_on))
        hp_coef = d.coef[2] if p.cooling else d.coef[3]
        for i in range(hours):
            rhs = d.coef[0] * d.w_out[i] + d.base[i]
            if hp is not None:
                m.add(
                    [wv[i + 1], wv[i], on[i], v["hp"][i]],
                    [1, -(1 - d.coef[0]), -d.coef[1] * d.on_kw[i], -hp_coef],
                    rhs,
                    rhs,
                )
            else:
                rhs += hp_coef * (p.hp_forecast[i] if p.hp_forecast is not None else 0.0)
                m.add([wv[i + 1], wv[i], on[i]], [1, -(1 - d.coef[0]), -d.coef[1] * d.on_kw[i]], rhs, rhs)
            m.add([wv[i + 1], over[i]], [1, -1], -np.inf, d.top[i])
            m.add([wv[i + 1], beyond[i]], [1, -1], -np.inf, d.limit[i])
            if not (p.offset and i == 0):
                m.add([wv[i + 1], on[i]], [1, -10], d.low[i] - 10, np.inf)  # no drying below the band

    if p.contracted_kw:  # drawing more than the contracted power only as a last resort (D-50)
        v["over"] = over_kw = m.var(n, cost=w.over_contract * p.step_h)
    for k in range(n):
        hour = (k + p.offset) // 4
        cols, vals = [v["imp"][k], v["exp"][k], ch[k], dis[k]], [1, -1, -1, 1]
        if t is not None:
            cols += [v["wh"][k], v["res"][k]]
            vals += [-1, -1]
        if d is not None:
            cols.append(on[hour])
            vals.append(-d.on_kw[hour])
        if hp is not None:
            cols.append(v["hp"][hour])
            vals.append(-1)
        for var, kw in cycle_load[k]:
            cols.append(var)
            vals.append(-kw)
        m.add(cols, vals, p.known_load[k], p.known_load[k])
        if p.contracted_kw:
            m.add([v["imp"][k], over_kw[k]], [1, -1], -np.inf, p.contracted_kw)
    return m, v


@dataclass
class Plan:
    """The plan for every step (15 minutes) and every hour of the horizon; empty when no plan was found."""

    found: bool
    status: str
    charge: np.ndarray | None = None
    discharge: np.ndarray | None = None
    soc: np.ndarray | None = None
    grid: np.ndarray | None = None  # kW, positive when buying
    wh: np.ndarray | None = None  # water heater's heat pump, electric kW per step
    res: np.ndarray | None = None  # its backup resistance
    heat: np.ndarray | None = None  # heat in the tank at the end of each step
    starts: dict = field(default_factory=dict)  # cycle key -> start step
    dehum_on: np.ndarray | None = None  # per hour
    hp: np.ndarray | None = None  # per hour, kW
    hp_running: np.ndarray | None = None
    temp: np.ndarray | None = None  # indoor temperature at the end of each hour
    humidity_w: np.ndarray | None = None  # humidity ratio at the end of each hour
    objective: float | None = None


def solve(p, attempts=ATTEMPTS):
    """Build and solve problem ``p``."""
    m, v = build(p)
    x, result = m.solve(attempts)
    if x is None:
        return Plan(False, getattr(result, "message", "no plan found"))
    plan = Plan(True, result.message, objective=float(result.fun))
    plan.charge, plan.discharge = x[v["ch"]], x[v["dis"]]
    plan.soc = x[v["soc"]][1:]
    plan.grid = x[v["imp"]] - x[v["exp"]]
    if p.tank is not None:
        plan.wh, plan.res = x[v["wh"]], x[v["res"]]
        plan.heat = x[v["heat"]][1:]
    plan.starts = {key: int(options[np.argmax(x[s])]) for key, (s, options, _) in v["starts"].items()}
    if p.dehumidifier is not None:
        plan.dehum_on = x[v["on"]] > 0.5
        plan.humidity_w = x[v["w"]][1:]
    if p.heat_pump is not None:
        plan.hp = x[v["hp"]]
        plan.hp_running = x[v["running"]] > 0.5
        plan.temp = x[v["temp"]][1:]
    return plan
