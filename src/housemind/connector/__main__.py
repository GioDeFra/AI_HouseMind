"""Start the connector service: python -m housemind.connector"""

from housemind.common.events import (
    FORECASTS_UPDATED,
    NOTIFICATIONS_SEND,
    PLAN_UPDATED,
    COMMANDS_REQUEST,
    PREFIX,
    RULES_CHANGED,
    CommandRequest,
    ForecastsUpdated,
    Health,
    Notification,
    PlanUpdated,
    RulesChanged,
)
from housemind.common.service import Service
from housemind.connector.api import ConnectorApi
from housemind.connector.job import Connector
from housemind.connector.presence import on_rules
from housemind.connector.schema import MIGRATIONS

EVERY_S = 300  # new readings every 5 minutes (data contract SLA)


def main():
    # before the setup the connector already answers the setup page, without its five-minute job
    service = Service("connector", MIGRATIONS, wait_for_setup=False)
    connector = Connector(service.settings)
    monitor = connector.monitor
    service.on(f"{PREFIX}/health/+", Health, monitor.on_health)
    service.on(FORECASTS_UPDATED, ForecastsUpdated, monitor.on_forecast)
    service.on(PLAN_UPDATED, PlanUpdated, monitor.on_plan)
    service.on(NOTIFICATIONS_SEND, Notification, monitor.on_notification)
    service.on(RULES_CHANGED, RulesChanged, on_rules)  # the sources of home empty and night (HOUSE-104)
    service.on(COMMANDS_REQUEST, CommandRequest, connector.commander.on_command)  # automatic mode (HOUSE-118)
    api = ConnectorApi(service.settings, service.config, connector.home_assistant)
    service.serve_api(api.build(service.settings.api_key()))
    service.run(connector if service.config else None, every_s=EVERY_S)


if __name__ == "__main__":
    main()
