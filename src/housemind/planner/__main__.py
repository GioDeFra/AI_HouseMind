"""Start the planner service: python -m housemind.planner"""

from housemind.common.events import FORECASTS_UPDATED, ForecastsUpdated
from housemind.common.service import Service
from housemind.planner.job import Planner
from housemind.planner.schema import MIGRATIONS


def main():
    service = Service("planner", MIGRATIONS)
    planner = Planner()
    service.on(FORECASTS_UPDATED, ForecastsUpdated, planner.on_forecast)
    service.run()


if __name__ == "__main__":
    main()
