"""The forecaster's work.

Events: the series and the weather from the connector are stored as they arrive. Every hour: the baseline
rule and the champion both forecast the next 24 hours (the model in shadow), and the forecast of the
active source is sent to the planner. Once a day: yesterday is scored, drift is checked and, when due, a
new version is trained.

The work on a quantity starts when its first data arrive, not at the next hour or day: a new home gets its
first forecast within minutes of the history, and until a first version is trained a training is tried
every hour, so the first model comes as soon as the history is long enough.

The models of the devices the plan controls (D-69) are fitted here too, once a week, and every day while a
device has none.

The heavy study runs on a paired PC (HOUSE-93): each night the forecaster marks a study as due when it is, and
the weekly retraining uses the hyperparameters and the window of the last study. A version a study sent runs
in shadow as challenger until it beats the champion.

A change in the home (D-61), declared from the setup page or confirmed by the administrator, puts only the
quantity it touches back on the baseline rule; its model and studies then use only the days since the change.
When nobody declared it but the error stays high and the inputs drift for several nights, the administrator
is asked whether something changed since the day the error rose.
"""

import logging
from datetime import UTC, datetime, timedelta

from housemind.common import metrics
from housemind.common.events import (
    FORECASTS_UPDATED,
    NOTIFICATIONS_SEND,
    ForecastStep,
    ForecastsUpdated,
    Notification,
)
from housemind.common.devices import plans_measured_devices
from housemind.common.times import floor
from housemind.forecaster.baseline import baseline_forecast
from housemind.forecaster.data import (
    Home,
    has_data,
    kept_extras,
    observations,
    presence_declared,
    since_change,
    store_periods,
    store_presence,
    store_series,
    store_weather,
)
from housemind.forecaster.devices import refresh
from housemind.forecaster.ev import check_ev
from housemind.forecaster.features import HOUR
from housemind.forecaster.model import (
    PARAMS,
    calibrate,
    champion,
    ever_trained,
    load,
    model_forecast,
    reset,
    spec_for,
    train,
    usable,
)
from housemind.forecaster.monitor import (
    BASELINE,
    active_source,
    ask_before_training,
    challenger,
    data_drift,
    decide,
    evaluate_day,
    judge_challenger,
    level_change,
    model_source,
    retraining_due,
    store_forecast,
    suspicious,
    training_request,
    undeclared_change,
)
from housemind.forecaster.studies import due_reason, request, settings_of

log = logging.getLogger(__name__)
DAY = timedelta(days=1)
QUARTER = timedelta(minutes=15)
RETRAIN_2H_EVERY = timedelta(days=7)


def on_series(service, event):
    store_series(service.db, event)


def on_weather(service, event):
    store_weather(service.db, event)


def on_presence(service, event):
    """Home empty now and before (HOUSE-104): the alarm features of the notebooks read it in real time."""
    store_presence(service.db, event)


def on_periods(service, event):
    """Exceptional periods and changes in the home (D-61): a new change puts its quantity on the baseline rule."""
    for quantity, since in store_periods(service.db, event):
        retired = reset(service.db, quantity)
        log.info("%s changed at home on %s: %d models retired, back to the baseline rule", quantity, since, retired)


class Forecaster:
    def __init__(self, model_dir, clock=None):
        self.model_dir = model_dir
        self.clock = clock or (lambda: datetime.now(UTC))
        self.last_issue = {}
        self.last_day = {}
        self.last_try = {}
        self.last_quarter = {}
        self.last_devices = None

    def quantities(self, config):
        """Consumption always, PV with solar panels, the heat pump with a power sensor of its own (D-60); first the
        consumption without the devices the plan moves, when they are measured, which the plan starts from (D-42)."""
        found = ["consumption", "pv"] if config.sensors.pv else ["consumption"]
        if plans_measured_devices(config):
            found.insert(0, "non_controllable")
        if any(d.kind == "heat_pump" and d.power for d in config.devices):
            found.append("heat_pump")
        return found

    def __call__(self, service):
        now = self.clock()
        home = Home.of(service.config, presence=presence_declared(service.db))
        today, issue = floor(now, DAY), floor(now, HOUR)
        for quantity in self.quantities(service.config):
            if not has_data(service.db, quantity):
                continue
            expected = spec_for(quantity, "24h", self.sources_of(service, quantity, home))
            if self.last_day.get(quantity) != today:
                self.daily(service, quantity, home, now, today)
                self.last_day[quantity], self.last_try[quantity] = today, issue
            elif self.last_try.get(quantity) != issue and not ever_trained(service.db, quantity, expected):
                self.retrain(service, quantity, home, now, "no model yet")
                self.last_try[quantity] = issue
            if self.last_issue.get(quantity) != issue and self.forecast(service, quantity, home, issue):
                self.last_issue[quantity] = issue
            quarter = floor(now, QUARTER)
            if self.last_quarter.get(quantity) != quarter and self.forecast_2h(service, quantity, home, quarter):
                self.last_quarter[quantity] = quarter
        service.activity = self.what_now(service)
        plans_devices = any(d.kind != "battery" for d in service.config.devices)
        if self.last_devices != today and plans_devices and has_data(service.db, "consumption"):
            # a device model that fails to fit must not stop the forecasts: its device keeps its own controller
            try:
                refresh(service, now)
            except Exception:
                log.exception("device models not fitted")
            self.last_devices = today

    def what_now(self, service):
        """What the forecaster does, in plain words, for the control page (HOUSE-149)."""
        with_model, waiting = [], []
        for quantity in self.quantities(service.config):
            row = champion(service.db, quantity)
            if row is not None:
                with_model.append(quantity)
                continue
            change = since_change(service.db, quantity)
            waiting.append(f"{quantity} (since {change:%Y-%m-%d})" if change else quantity)
        parts = []
        if with_model:
            parts.append(f"Forecasting every hour with the model of {', '.join(with_model)}")
        if waiting:
            parts.append(
                f"Base rule for {', '.join(waiting)}: a model needs four weeks of data of the home, ending today"
            )
        return "; ".join(parts) or "Waiting for the first readings"

    def sources_of(self, service, quantity, home, horizon="24h"):
        """The sources a model of ``quantity`` reads here: the home's, with the extra sensors its study kept."""
        home = Home.of(home)
        return home.sources(kept_extras(service.db, quantity, home, horizon))

    def daily(self, service, quantity, home, now, today):
        home = Home.of(home)
        scored = evaluate_day(service.db, quantity, today - DAY)
        if scored:
            log.info("%s yesterday: %s", quantity, {s: round(v["pinball"], 3) for s, v in scored.items()})
        verdict = judge_challenger(service.db, quantity)
        if verdict:
            log.info("%s: the version from the study is %s", quantity, verdict)
        self.daily_2h(service, quantity, home, now)
        if quantity == "heat_pump":
            for horizon in ("24h", "2h"):
                found = calibrate(service.db, quantity, home, now, horizon)
                if found is not None:
                    log.info("heat pump %s: nearly-off hours calibrated in %d groups of leads", horizon, len(found))
        for source, result in scored.items():
            method = BASELINE if source == BASELINE else "model"
            metrics.FORECAST_PINBALL.labels(quantity, method).set(result["pinball"])
            metrics.FORECAST_COVERAGE.labels(quantity, method).set(result["coverage"])
        drift = data_drift(service.db, quantity, home, now)
        for feature, value in drift.items():
            metrics.DRIFT_PSI.labels(quantity, feature).set(value)
        ratio = level_change(service.db, quantity, home, now)
        if ratio is not None:
            metrics.LEVEL_RATIO.labels(quantity).set(ratio)
        if suspicious(ratio):
            # it may be a real change in the home, or data someone altered: a person decides (D-51)
            reason = ask_before_training(service.db, quantity, f"level changed by a factor {ratio:.1f}", now)
            if reason:
                message = (
                    f"In the last days the level of {quantity} is {ratio:.1f} times the usual one. "
                    "If something changed in the home (an electric car, an empty home) confirm it on the control "
                    "page: until then the model is not retrained."
                )
                service.bus.publish(
                    NOTIFICATIONS_SEND, Notification(source=service.name, title="HouseMind", message=message)
                )
                metrics.NOTIFICATIONS.labels(service.name).inc()
            metrics.PENDING_REQUESTS.set(
                len(service.db.execute("SELECT id FROM training_requests WHERE status = 'pending'").fetchall())
            )
            return
        if quantity == "consumption":  # not while a sudden change waits for the administrator
            self.ask_about_car(service, now, home)
        changed_on = undeclared_change(service.db, quantity)
        if changed_on is not None:
            self.ask_about_change(service, quantity, changed_on, now)
        expected = spec_for(quantity, "24h", self.sources_of(service, quantity, home))
        study = due_reason(
            service.db, quantity, now, since_change=since_change(service.db, quantity), expected=expected
        )
        if study and request(service.db, quantity, study, now):
            log.info("%s: a study is due on the paired PC (%s)", quantity, study)
        reason = retraining_due(service.db, quantity, drift, now, self.sources_of(service, quantity, home))
        if reason:
            self.retrain(service, quantity, home, now, reason)

    def ask_about_car(self, service, now, home):
        """Long blocks of 3-7 kW in the consumption: the administrator is asked about a car (D-44, HOUSE-115)."""
        found = check_ev(service.db, service.config, now, home.tz)
        if found is None:
            return
        log.info("the consumption shows a car charging: the administrator is asked (%s)", found)
        message = (
            f"In the last 30 days the consumption rose by about {found['kw']} kW for hours at a time, on "
            f"{found['days']} days: is an electric car charging at home? Answer on the control page."
        )
        service.bus.publish(NOTIFICATIONS_SEND, Notification(source=service.name, title="HouseMind", message=message))
        metrics.NOTIFICATIONS.labels(service.name).inc()

    def retrain(self, service, quantity, home, now, reason):
        """A light training on the server, with the hyperparameters, trees, window and band of the last study."""
        found = settings_of(service.db, quantity)
        kwargs = {}
        if found:
            since = found.get("since")
            days = found.get("window_days")
            kwargs["since"] = datetime.fromisoformat(since) if since else now - timedelta(days=days) if days else None
            kwargs["params"] = {**PARAMS, **found["params"]}
            kwargs["trees"] = found.get("trees")
            study_model = service.db.execute(
                "SELECT m.file FROM studies s JOIN models m ON m.id = s.model_id WHERE s.quantity = ?"
                " AND s.status = 'done' ORDER BY s.id DESC LIMIT 1",
                (quantity,),
            ).fetchone()
            if study_model is not None:
                kwargs["band"] = load(study_model["file"]).get("band")
        model_id, report = train(service.db, quantity, home, now, self.model_dir, **kwargs)
        log.info("training (%s): %s", reason, report)
        row = champion(service.db, quantity)
        if model_id is None:
            outcome = "not_enough_data"
        else:
            outcome = "champion" if row is not None and row["id"] == model_id else "kept_aside"
        metrics.TRAININGS.labels(quantity, outcome).inc()

    def daily_2h(self, service, quantity, home, now):
        """The 2-hour model: trained once there are four weeks of 15-minute data, then every week (D-60)."""
        row = champion(service.db, quantity, "2h")
        expected = spec_for(quantity, "2h", self.sources_of(service, quantity, home, "2h"))
        last = service.db.execute(
            "SELECT MAX(trained_at) FROM models WHERE quantity = ? AND horizon = '2h'", (quantity,)
        ).fetchone()[0]
        if usable(row, expected) and last and now - datetime.fromisoformat(last) < RETRAIN_2H_EVERY:
            return
        model_id, report = train(service.db, quantity, home, now, self.model_dir, horizon="2h")
        log.info("2-hour training: %s", report)
        if model_id is not None:
            metrics.TRAININGS.labels(f"{quantity}-2h", "trained").inc()

    def forecast_2h(self, service, quantity, home, issue):
        """Every 15 minutes, the next 2 hours: the 2-hour model, or the 24-hour forecast in use until it exists."""
        row = champion(service.db, quantity, "2h")
        steps, method = [], "24h"
        if usable(row, spec_for(quantity, "2h", self.sources_of(service, quantity, home, "2h"))):
            steps, method = model_forecast(service.db, quantity, issue, home, "2h", row=row), model_source(row)
        if not steps:
            method = "24h"
            found = service.db.execute(
                "SELECT valid_at, p10, p50, p90 FROM forecasts WHERE quantity = ? AND horizon = '24h' AND source = ?"
                " AND issued_at = (SELECT MAX(issued_at) FROM forecasts WHERE quantity = ? AND horizon = '24h'"
                " AND issued_at <= ?) AND valid_at >= ? AND valid_at < ? ORDER BY valid_at",
                (
                    quantity,
                    f"{quantity}:{active_source(service.db, quantity)}",
                    quantity,
                    issue.isoformat(),
                    floor(issue, HOUR).isoformat(),
                    (issue + 2 * HOUR).isoformat(),
                ),
            ).fetchall()
            steps = [(datetime.fromisoformat(r["valid_at"]), r["p10"], r["p50"], r["p90"]) for r in found]
        if not steps:
            return False
        store_forecast(service.db, quantity, issue, method, steps, horizon="2h")
        event = ForecastsUpdated(
            source=service.name,
            issued_at=issue,
            quantity=quantity,
            horizon="2h",
            method=method,
            steps=[ForecastStep(valid_at=t, p10=p10, p50=p50, p90=p90) for t, p10, p50, p90 in steps],
        )
        service.bus.publish(FORECASTS_UPDATED, event)
        return True

    def ask_about_change(self, service, quantity, since, now):
        """Has something changed at home since ``since``? Asked once; a "no" is not asked again for a week."""
        day = since.astimezone(Home.of(service.config).tz).strftime("%d/%m")
        reason = ask_before_training(service.db, quantity, f"error high since {since.date()}", now, "change", since)
        if not reason:
            return
        message = (
            f"The forecasts of {quantity} have missed more than usual for a few days. Has something changed in the home "
            f"since {day} (a new appliance, one more person)? Answer on the control page."
        )
        service.bus.publish(NOTIFICATIONS_SEND, Notification(source=service.name, title="HouseMind", message=message))
        metrics.NOTIFICATIONS.labels(service.name).inc()

    def on_decision(self, service, event):
        """The administrator approved or refused a training held back by a sudden drift, or answered whether
        something changed at home. A "yes" to the change arrives as a dated change from the connector; a "no"
        as an exceptional period, left out of training."""
        now = self.clock()
        decided = decide(service.db, event.quantity, event.approve, now, event.kind)
        metrics.PENDING_REQUESTS.set(
            len(service.db.execute("SELECT id FROM training_requests WHERE status = 'pending'").fetchall())
        )
        if not decided or not event.approve or event.kind == "change":
            return
        home = Home.of(service.config, presence=presence_declared(service.db))
        self.retrain(service, event.quantity, home, now, "approved by the admin")
        row = training_request(service.db, event.quantity, ["approved"])
        with service.db:
            service.db.execute("UPDATE training_requests SET status = 'done' WHERE id = ?", (row["id"],))

    def forecast(self, service, quantity, home, issue):
        """Forecast from ``issue``; False if the recent data are not there yet, to try again at the next run."""
        steps = {BASELINE: baseline_forecast(observations(service.db, quantity), issue, home.tz)}
        row = champion(service.db, quantity)
        expected = spec_for(quantity, "24h", self.sources_of(service, quantity, home))
        if usable(row, expected):
            steps[model_source(row)] = model_forecast(service.db, quantity, issue, home, row=row)
        study = challenger(service.db, quantity)
        if usable(study, expected):  # in shadow: stored and scored, never sent
            store_forecast(
                service.db,
                quantity,
                issue,
                model_source(study),
                model_forecast(service.db, quantity, issue, home, row=study),
            )
        for source, values in steps.items():
            store_forecast(service.db, quantity, issue, source, values)
        source = active_source(service.db, quantity)
        chosen = steps.get(source) or steps[BASELINE]
        metrics.MODEL_IN_USE.labels(quantity).set(0 if source == BASELINE or not steps.get(source) else 1)
        metrics.MODEL_VERSION.labels(quantity).set(row["version"] if row is not None else 0)
        if not chosen:
            return False
        event = ForecastsUpdated(
            source=service.name,
            issued_at=issue,
            quantity=quantity,
            method=source if steps.get(source) else BASELINE,
            steps=[ForecastStep(valid_at=t, p10=p10, p50=p50, p90=p90) for t, p10, p50, p90 in chosen],
        )
        service.bus.publish(FORECASTS_UPDATED, event)
        return True
