"""Metrics every service exposes for Prometheus on /metrics (monitoring phase, D-53).

Each service updates only its own; the names say what they measure, the labels which part. Nothing here
carries personal data or secrets: counts, durations, errors, scores.
"""

from prometheus_client import Counter, Gauge, Histogram, start_http_server

# every service
UP = Gauge("housemind_up", "1 while the service runs", ["service"])
JOBS = Counter("housemind_job_runs_total", "Periodic work done, by result", ["service", "result"])
JOB_SECONDS = Histogram("housemind_job_seconds", "Time of one periodic run", ["service"])
EVENTS = Counter(
    "housemind_events_received_total", "Events handled, by topic and result", ["service", "topic", "result"]
)
LAST_WORK = Gauge("housemind_last_work_timestamp_seconds", "When the service last finished some work", ["service"])

# connector: is the data arriving, and is it good?
READINGS = Counter("housemind_readings_total", "Readings received, by outcome", ["source", "outcome"])
NEWEST_READING = Gauge("housemind_newest_reading_timestamp_seconds", "Time of the newest reading stored")
INVALID_INTERVALS = Counter("housemind_invalid_intervals_total", "Intervals left missing, by rule", ["rule"])
WEATHER_ISSUED = Gauge("housemind_weather_issued_timestamp_seconds", "Issue time of the latest weather forecast")

# forecaster: is the model good, and is the world still the one it learned?
FORECAST_PINBALL = Gauge("housemind_forecast_pinball", "Pinball loss of the last scored day", ["quantity", "method"])
FORECAST_COVERAGE = Gauge(
    "housemind_forecast_coverage", "Share of values inside P10-P90 on the last scored day", ["quantity", "method"]
)
MODEL_IN_USE = Gauge("housemind_model_in_use", "1 if the planner gets the model, 0 if the baseline rule", ["quantity"])
MODEL_VERSION = Gauge("housemind_model_version", "Version of the champion model (0: none)", ["quantity"])
DRIFT_PSI = Gauge(
    "housemind_drift_psi", "Population stability index of an input over the last week", ["quantity", "feature"]
)
LEVEL_RATIO = Gauge("housemind_level_ratio", "Recent typical level over the training one", ["quantity"])
TRAININGS = Counter("housemind_trainings_total", "Trainings, by outcome", ["quantity", "outcome"])
PENDING_REQUESTS = Gauge("housemind_training_requests_pending", "Trainings waiting for the administrator")

# planner: does the plan save, and is it safe?
PLAN_SAVING = Gauge("housemind_plan_saving_eur", "Estimated saving of the latest 24-hour plan")
PLAN_COST = Gauge("housemind_plan_cost_eur", "Estimated cost of the latest 24-hour plan")
PLANS = Counter("housemind_plans_total", "Plans made, by kind (optimal or safe fallback)", ["kind"])
PLAN_SECONDS = Histogram(
    "housemind_plan_solve_seconds", "Time to solve one plan", buckets=(0.01, 0.05, 0.1, 0.5, 1, 5, 10, 30, 60)
)
PLAN_LAST_SECONDS = Gauge("housemind_plan_last_solve_seconds", "Time the latest plan took, solver included (D-70)")
PLAN_DEVICES = Gauge("housemind_plan_devices", "Devices the latest plan moves, battery excluded")
TRAINER_REQUESTS = Counter("housemind_trainer_requests_total", "Calls from a paired PC", ["path", "status"])
NOTIFICATIONS = Counter("housemind_notifications_total", "Notifications sent to the family", ["service"])
COMMANDS = Counter("housemind_commands_total", "Commands to the devices, by what became of them", ["device", "result"])


def serve(port, host="0.0.0.0"):  # noqa: S104 - one container per service in compose; 127.0.0.1 in the add-on
    """Expose /metrics on ``port`` (0: off). Only on the internal network: the port is never published."""
    if port:
        start_http_server(port, addr=host)
