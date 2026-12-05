"""Start the forecaster service: python -m housemind.forecaster"""

from housemind.common.events import (
    PERIODS_CHANGED,
    PRESENCE_UPDATED,
    HISTORY_PROGRESS,
    RULES_CHANGED,
    SERIES_UPDATED,
    TRAINING_DECISION,
    WEATHER_UPDATED,
    PeriodsChanged,
    PresenceUpdated,
    HistoryProgress,
    RulesChanged,
    SeriesUpdated,
    TrainingDecision,
    WeatherUpdated,
)
from housemind.common.service import Service
from housemind.forecaster.job import Forecaster, on_periods, on_presence, on_series, on_weather
from housemind.forecaster.schema import MIGRATIONS
from housemind.forecaster.status_api import REPORTS, StatusApi
from housemind.forecaster.trainer_api import serve, taking_in_of

EVERY_S = 300  # checks every 5 minutes whether a new hour or a new day has started


def main():
    service = Service("forecaster", MIGRATIONS)
    service.on(SERIES_UPDATED, SeriesUpdated, on_series)
    service.on(WEATHER_UPDATED, WeatherUpdated, on_weather)
    service.on(PERIODS_CHANGED, PeriodsChanged, on_periods)
    service.on(PRESENCE_UPDATED, PresenceUpdated, on_presence)
    forecaster = Forecaster(service.settings.data_dir / "models")
    # the rules of the home as the pages last sent them, for the one-year replay of a PC (HOUSE-151)
    rules = {}
    service.on(RULES_CHANGED, RulesChanged, lambda _, event: rules.update(rules=event.rules))
    # how much of an imported history is still on its way, for the page of the PC (HOUSE-158)
    progress = {}
    service.on(HISTORY_PROGRESS, HistoryProgress, lambda _, event: progress.update(last=event))
    if service.settings.trainer_port:
        serve(
            service.settings.trainer_port,
            service.settings.database("forecaster"),
            service.config,
            model_dir=str(service.settings.data_dir / "models"),
            report_dir=service.settings.data_dir / REPORTS,
            metrics_urls=service.settings.metrics_urls,
            rules=lambda: rules.get("rules"),
            progress=lambda: taking_in_of(progress.get("last")),
        )
    service.on(TRAINING_DECISION, TrainingDecision, forecaster.on_decision)
    status = StatusApi(service.settings, forecaster.quantities(service.config))
    service.serve_api(status.build(service.settings.api_key()))
    service.run(forecaster, every_s=EVERY_S)


if __name__ == "__main__":
    main()
