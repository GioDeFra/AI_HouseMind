"""Start the connector service: python -m housemind.connector"""

from housemind.common.events import (
    FORECASTS_UPDATED,
    NOTIFICATIONS_SEND,
    PLAN_UPDATED,
    PREFIX,
    ForecastsUpdated,
    Health,
    Notification,
    PlanUpdated,
)
from housemind.common.service import Service
from housemind.connector.job import Connector
from housemind.connector.schema import MIGRATIONS

EVERY_S = 300  # new readings every 5 minutes (data contract SLA)


def main():
    service = Service("connector", MIGRATIONS)
    connector = Connector(service.settings)
    monitor = connector.monitor
    service.on(f"{PREFIX}/health/+", Health, monitor.on_health)
    service.on(FORECASTS_UPDATED, ForecastsUpdated, monitor.on_forecast)
    service.on(PLAN_UPDATED, PlanUpdated, monitor.on_plan)
    service.on(NOTIFICATIONS_SEND, Notification, monitor.on_notification)
    service.run(connector, every_s=EVERY_S)


if __name__ == "__main__":
    main()
