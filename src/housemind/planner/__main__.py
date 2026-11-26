"""Start the planner service: python -m housemind.planner"""

from housemind.common.events import FORECASTS_UPDATED, RULES_CHANGED, ForecastsUpdated, RulesChanged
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
    service.serve_api(PlannerApi(service.settings, service.config, planner).build(service.settings.api_key()))
    service.run()


if __name__ == "__main__":
    main()
