"""Start the planner service: python -m housemind.planner"""

from housemind.common.events import (
    COMMANDS_RESULT,
    CYCLE_REQUESTED,
    STATE_UPDATED,
    DEVICES_UPDATED,
    FORECASTS_UPDATED,
    PRESENCE_UPDATED,
    RULES_CHANGED,
    SERIES_UPDATED,
    WEATHER_UPDATED,
    CommandResult,
    CycleRequested,
    DevicesUpdated,
    ForecastsUpdated,
    PresenceUpdated,
    RulesChanged,
    SeriesUpdated,
    StateUpdated,
    WeatherUpdated,
)
from housemind.common.service import Service
from housemind.planner.api import PlannerApi
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS


def main():
    service = Service("planner", MIGRATIONS)
    planner = Planner()
    planner.load_rules(service)
    service.on(FORECASTS_UPDATED, ForecastsUpdated, planner.on_forecast)
    service.on(RULES_CHANGED, RulesChanged, planner.on_rules)
    service.on(DEVICES_UPDATED, DevicesUpdated, planner.on_devices)
    service.on(SERIES_UPDATED, SeriesUpdated, planner.on_series)
    service.on(WEATHER_UPDATED, WeatherUpdated, planner.on_weather)
    service.on(PRESENCE_UPDATED, PresenceUpdated, planner.on_presence)
    service.on(CYCLE_REQUESTED, CycleRequested, planner.on_request)
    service.on(STATE_UPDATED, StateUpdated, planner.on_state)
    service.on(COMMANDS_RESULT, CommandResult, planner.on_result)
    service.serve_api(PlannerApi(service.settings, service.config, planner).build(service.settings.api_key()))
    service.run()


if __name__ == "__main__":
    main()
