# HouseMind

**An add-on for Home Assistant that plans when the home uses energy, to spend less without giving up comfort.**

HouseMind reads the sensors of the home through Home Assistant, forecasts consumption and solar production for the
next 24 hours and plans when it is worth charging the battery, heating or cooling, warming the water, running the
appliances and charging the car. It starts by giving advice; each device can then be handed over to HouseMind, one at
a time, and it sends the commands itself. A dashboard shows what is happening and what is planned, and an assistant
built on a language model of the family's choice explains each decision in plain words. Notifications arrive only
when there is something worth doing.

Each home learns from its own data. HouseMind does not ship pre-trained models: it starts with a simple rule and
switches to a model trained on the home only when the model forecasts better. The heavy training runs on a PC of the
family, at night, and the data never leave the home.

**Version 1.0.0.** HouseMind installs as an add-on from this repository, on amd64 and aarch64. It has been run end
to end on a real Home Assistant with the history of a real home, and the method was developed and checked on the
NIST Net-Zero Energy Residential Test Facility.

- [Installation](docs/install.md)
- [User guide](docs/user-guide.md)
- [Training on a PC of the home](docs/trainer.md)

## How it works

```mermaid
flowchart LR
    M[Weather<br/>Open-Meteo] --> P
    T[Electricity<br/>price] --> O
    F[Family<br/>preferences] --> O
    subgraph HM[HouseMind · add-on]
        P[1 · Forecasts] --> O[2 · Optimizer] --> C[3 · Dashboard<br/>and assistant]
    end
    C <--> FAM[Family]
    C <-.-> LLM[LLM via API]
    HA[Home Assistant] -- sensor readings --> P
    O -- device commands --> HA
    PC[PC of the home<br/>trainer] -. models .-> P
```

1. **Forecasts.** Every hour HouseMind forecasts the consumption of the home, the solar production and the heat
   pump, 24 hours and 2 hours ahead, with a band of uncertainty (P10 to P90). Until a model trained on the home
   does better, it uses a baseline rule built from the previous days.
2. **Plan.** An optimizer plans every device of the home for the next 24 hours in 15-minute steps, within the
   rules the family set: quiet hours, comfort band, time by which the car must be charged, battery reserve. It
   plans again every hour and whenever something changes.
3. **Advice or commands.** Each device is in advice mode until the administrator moves it to automatic, after a
   24-hour trial. In automatic mode every command is checked against the limits of the device and the comfort
   band, and read back; when someone changes the device by hand, HouseMind steps aside.
4. **Learning.** Every night a paired PC repeats the study of the notebooks on the data of the home and proposes
   a new model. The home server uses it only if it beats the current one on the following week.

Home Assistant stays at the center of the home: sensors, devices, users and notifications are managed there, and
HouseMind adds forecasts and decisions on top.

## Results

The method was designed on one house and then tested, unchanged, on another one. The two sets of results answer
different questions and should be read that way:

- **NIST, development.** Features, model, hyperparameters and optimizer were chosen on this house. Its results show
  that the method works and that the add-on reproduces the notebooks, but the full-year figures are optimistic: the
  choices were made on the same year. The reference figure is the one of the test months, kept apart.
- **Pecan Street, external test.** A home never used during development, with every choice frozen on NIST. This is
  the figure to quote for HouseMind.

### Development house (NIST)

Replay of March 2015 to January 2016 with out-of-sample forecasts, an example tariff and a simulated 10 kWh battery
(`notebooks/optimizer/01_optimizer.ipynb`):

| | Net bill | Self-sufficiency |
|---|---|---|
| Devices on their own controllers, with the battery | 279.3 € | 62.9 % |
| HouseMind optimizer | 130.7 € (−53 %) | 71.0 % |
| HouseMind optimizer, perfect forecasts | 87.1 € | 73.2 % |

On the test months (November to January), not used for any choice, the saving is **15 %**: this is the reference
figure for the NIST house. The heat pump starts less often, while the time outside the comfort band rises; both are
discussed in the notebook.

The same year in closed loop with the services (`PYTHONPATH=src python tests/nist_year.py`) replays the house with
the planner of the add-on in place of the notebook's own: XGBoost forecasts retrained every week on the past only,
device models refitted every week, the home empty read from the alarm. The bill is 122.7 € against 279.3 € for the
same home with every device on its own controller and the battery in its default mode (−56 %). Comfort is
499.5 °C·h outside the band with someone home against 365.3 °C·h without HouseMind, 36.4 against 33.1 kWh of hot
water missing, and no hour above 60 % humidity. Of 8761 plans none fell back to the safe plan. Like the notebook's
full year, this checks that the services behave as the study, not how much a new home would save.

The study that the PC repeats on each home gives the same scores as the notebooks on the NIST year, with the
notebooks' folds and parameters (`python -m housemind.trainer.nist`; nMAE, study / notebook):

| | 24 h | 2 h |
|---|---|---|
| Consumption | 7.64 / 7.64 % | 6.20 / 6.20 % |
| Solar production | 25.42 / 25.41 % | 21.62 / 21.58 % |
| Heat pump | 33.60 / 31.95 % | 32.71 / 32.08 % |

The P10–P90 coverage is within 3 points everywhere. The heat pump at 24 h is 5 % above the notebook, which also
reads the simulated alarm.

### External test on a real home (Pecan Street)

The add-on was installed on a Home Assistant server and set up with about one year of the Pecan Street home 4373
(solar panels, electric car, dishwasher, washing machine, dryer, air conditioning, no battery), imported as CSV. A PC
of the home was paired and played the year again with HouseMind (`src/housemind/trainer/replay.py`):

| | Bill of the year |
|---|---|
| The home as it went | 2336 $ |
| With HouseMind | 2230 $ (−4.5 %) |
| With HouseMind and perfect forecasts | 2211 $ (−5.4 %, the upper bound) |

The models reach 84 % of the saving that perfect forecasts would give: what limits the saving here is how much of the
home can be moved (only the car and three appliances), not the quality of the forecasts. With a 10 kWh, 5 kW battery
tried in the replay:

| | Bill of the year |
|---|---|
| The same battery on its own | 2049 $ |
| The battery planned by HouseMind | 1971 $ (−15.6 % against the home without a battery, −3.8 % against the battery on its own) |

How the year was played, and why no information from the future enters it:

- **Walk-forward.** The 340 days are played hour by hour. At the start of each week a model is trained from scratch
  on the rows whose target ended before that week, and it forecasts the next 24 hours at every hour of the week.
- **Default settings, frozen on NIST.** Features, hyperparameters (`PARAMS` in `src/housemind/forecaster/model.py`)
  and optimizer are those chosen on the NIST house. Nothing is chosen on the Pecan data: no tuning, no choice of
  the training window, no selection of features. The studies the PC runs on the home are not used here.
- **Only what is known at the hour.** A forecast issued at an hour reads only hours that have already ended. The
  only scaling is the mean of the previous week; missing readings stay missing, with no imputation. The replay uses
  the median forecast, so no calibration of the band is involved. The weather was off for this home.
- **Decided on forecasts, settled on reality.** The plan of each hour is made on the forecasts of that hour; only
  then the hour is billed with what really happened. A cycle or a car charge is moved when it is started, with its
  real energy assumed known at that moment. The battery follows the rule of the add-on: it stores the real surplus,
  covers the real deficit and takes from the plan only the charges from the grid at cheap hours.
- **Perfect forecasts** use the real values on purpose: they are the bound, not an estimate.
- **Kept up to date.** The PC plays the year again every month. In use, HouseMind adapts to the home: the PC studies
  it and proposes a model, which replaces the one in use only if it forecasts better on the following week. From the
  day the first model of the home enters service, the replay plays the weeks after it with the settings of that
  study, which were chosen only on the data before that day; the weeks before keep the default settings. A dotted
  line on the monthly chart of the PC page marks the change.

The figures above were all played with the default settings: no model studied on the home had entered service yet.
Presence, the night button and the annotations of the family are left out of the replay, and the air conditioning is
kept as it ran, so they are a conservative estimate.

## Demo

A web page replays four weeks of the NIST house, one per season, and the whole year as the optimizer runs them: the
home minute by minute, the plan of each device, the savings, the alerts HouseMind would send and an assistant that
answers questions about the moment shown. The house rules can be changed from the page and the weeks recalculated.
Instructions in [`demo/README.md`](demo/README.md).

```bash
python demo/server.py    # then open http://localhost:8765
```

## Goals

| # | Goal | How we measure it |
|---|---|---|
| O1 | Spend less on energy | Net bill over a simulated year vs. the same home without HouseMind |
| O2 | Reliable forecasts | Quantile error vs. the baseline rule, on homes never used during development |
| O3 | Useful from day one | Setup time; days before the first piece of advice |
| O4 | Useful, not intrusive | Notifications per day; share that suggest a concrete action |
| O5 | Little data leaves the home | Data leaving the home network; accounts to create |
| O6 | Built like a product | Automated tests, CI, documentation, recorded decisions |

## Roadmap

| Milestone | Outcome | Version |
|---|---|---|
| **M0** · Kickoff | Goals, repository, Jira and Confluence | |
| **M1** · Design | Data, forecasts and optimizer studied on the NIST house; web demo; system design in SysML | v0.2.0 – v0.4.0 |
| **M2** · Foundations | Connector to Home Assistant, forecaster with baseline rule, model and drift, battery planner, closed-loop simulation, security, monitoring | v0.5.0 |
| **M3** · Test home | The NIST home replayed inside a real Home Assistant and checked end to end every week; read-only probe of a real Home Assistant | v0.6.0 |
| **M4** · Setup | Guided setup of home, contract, sensors, devices, map and rules; CSV history; control page | v0.7.0 |
| **M5** · Forecasts | The study of the notebooks on each home, run on a paired PC in Docker; same features in study and production; 2-hour models; heat pump | v0.8.0 |
| **M6a** · Optimizer | Device models learned on each home and one optimizer for notebook and planner, for every device | v0.9.0 |
| **M6b** · Advice | Dashboard in Home Assistant and on the HouseMind page, assistant on the LLM of the family's choice, notifications only when worth it | v0.10.0 |
| **M7** · Automatic | Commands to the devices, one at a time after a 24-hour trial, checked, read back and stopped by a change by hand | v0.11.0 |
| **M8** · Release | Installable add-on, pairing of the PC with a downloaded file, replay of the last year, dress rehearsal on a real server with a real home | v1.0.0 |

## Architecture

Five services, shipped as a single Home Assistant add-on. Each service is its own process with its own SQLite
database; they talk through MQTT events (a Mosquitto broker inside the add-on) and small internal REST APIs.

| Service | Responsibility |
|---|---|
| `connector` | The only contact with Home Assistant: readings, history, commands, notifications; weather and prices |
| `forecaster` | Baseline rules and quantile XGBoost for solar, consumption and heat pump, 24 h and 2 h; nightly comparison, weekly retraining, drift, changes in the home |
| `planner` | 24-hour plan of every device in 15-minute steps, every hour and when something changes; advice, device modes, commands in automatic mode, notifications |
| `assistant` | Chat with the LLM the user chooses (any OpenAI-compatible API); the only service holding the API key, kept as an add-on secret and hidden in the logs; a model on a machine of the home (Ollama) needs no key; read-only |
| `web` | Dashboard, setup and control page, through Ingress |

The heavy study of each home runs outside the add-on, on a PC of the family paired once (the `trainer`, in Docker,
at night and at low priority, or on the user's own machine through Tailscale): see [`docs/trainer.md`](docs/trainer.md).
Its model only enters as a challenger, and the data are deleted from the PC once the study is sent.

In development each service runs in its own container with Docker Compose, next to Home Assistant and the simulator.
Details are on Confluence, page *03 · Architecture*.

## Privacy

- Readings and history **stay on the home network**.
- Only the **location** (for weather) and the **minimum context** the assistant needs leave the home: the plan,
  the forecasts and the rules of the next hours, never the history of the readings, and only to the LLM the user
  chose, within a monthly spending limit.
- The **study** of the forecasts runs on a PC of the family, or on the user's own machine reached through
  Tailscale, never on a shared server; the data it needs are deleted from that machine once the study is sent.
- **No account** to create: Home Assistant users are used.
- Without internet, forecasts, plan and commands keep working. Only the assistant stops.
- Raw readings are kept **90 days**; the user can **export or delete** all the data.
- Every service has its own user on the MQTT broker and may use only its own topics. Threats, risks and the
  ALTAI checklist are on Confluence, page *11 · Security, privacy and risks*.

## Requirements

- Home Assistant OS or Supervised (add-on support required)
- A home server with an amd64 or aarch64 processor and at least 4 GB of RAM
- Consumption sensors, plus solar production and battery if present, already visible in Home Assistant
- Optional: a PC with Docker for the training of the models
- Optional: an API key for the assistant, or none with a model on a machine of the home (Ollama)

## Development and reproducing the results

The study and the services share one conda environment. Package versions are pinned in `environment.yml` and
`requirements.txt`; models and synthetic data use fixed seeds.

```bash
conda env create -f environment.yml
conda activate Housemind
pip install -e ".[dev]"
cp .env.example .env    # then fill in the values
pytest                  # every test on synthetic data, as the CI does
```

1. **Data.** Download the NIST NZERTF Year 2 data (see `notebooks/dataset_selection.ipynb` and `documents/NIST/`)
   into the folder set by `DATA_DIR` in `.env`. Datasets are never committed.
2. **Study.** Run the notebooks in the order their first cell gives, starting from `csv_to_parquet` and
   `eda/01_metadata_selection`. Every model run is logged to a local MLflow database inside `DATA_DIR`.
3. **Services.** `DATA_DIR=./data pytest tests/test_real_data.py` adds the closed loop on the NIST home, and
   `PYTHONPATH=src python tests/nist_year.py` replays the whole year with the services. The five services start
   with `docker compose -f deploy/compose.yaml up -d --build`.

The repository also has a test home that replays a recorded home inside a real Home Assistant and checks the whole
path every week in CI (`deploy/test-home.yaml`), and Prometheus and Grafana for the metrics (`deploy/monitoring/`).

## Repository layout

| Folder | Content |
|---|---|
| `notebooks/` | Study of the development house (NIST): `dataset_selection` and `csv_to_parquet` first |
| `notebooks/eda/` | Channel selection, minute cleaning, hourly quality review |
| `notebooks/target/` | Consumption target and the observation tables the models read |
| `notebooks/weather/` | Measured weather and real HRRR weather forecasts at the house |
| `notebooks/pv/` | PV production: table, analysis, forecasts 24 h and 2 h ahead |
| `notebooks/heat_pump/` | Heat pump and dehumidifier: analysis, forecasts 24 h and 2 h ahead, dehumidifier control |
| `notebooks/non_controllable/` | Non-controllable consumption: forecasts 24 h and 2 h ahead |
| `notebooks/flexible/` | Flexible loads: cycles, water heater, dehumidifier model and the device description for the optimizer |
| `notebooks/optimizer/` | Optimizer: plans battery, heat pump, water heater, appliances and dehumidifier over the NIST year |
| `notebooks/experiments/` | Register of discarded attempts and why |
| `demo/` | Web demo of the optimizer's NIST year, with house rules, the assistant chat and Home Assistant |
| `docs/` | Installation guide, user guide and the guide of the trainer on a PC |
| `docs/sysml/` | System model in SysML v2: goals and requirements, blocks, hourly cycle, device states |
| `docs/data-contract/` | Data contract for the sensor readings, in Open Data Contract Standard (ODCS) v3.2.0 |
| `src/housemind/` | The services: `common` (configuration, database, events) and `connector`, `forecaster`, `planner`, `assistant`, `web`; `testhome` replays a recorded home in Home Assistant |
| `tests/` | Tests of the services, run with pytest |
| `houses/` | Configuration of each home: sensors, devices, tariff |
| `addon/`, `repository.yaml` | The Home Assistant add-on and its repository; the image is `deploy/addon/Dockerfile`, Mosquitto and the five services started by `housemind.addon` |
| `deploy/` | Docker Compose for the services; `deploy/mosquitto/` broker settings, users and topic permissions; `deploy/monitoring/` Prometheus, alert rules and the Grafana dashboard; `deploy/test-home.yaml` and `deploy/homeassistant/` the test home |
| `.github/` | CI: repository checks, ruff, pytest, the pages in a browser (Playwright), the Docker images and the add-on images for amd64 and aarch64 |

Each notebook lists in its first cell the notebooks to run before it.

## Documentation

- **[Installation](docs/install.md)**, **[user guide](docs/user-guide.md)** and **[trainer](docs/trainer.md)** in this repository
- **[Confluence](https://giovdefran.atlassian.net/wiki/spaces/SCRUM/pages/98415)**: vision, requirements, architecture, datasets, costs, decisions, sprint log
- **[Jira](https://giovdefran.atlassian.net/jira/software/projects/HOUSE/boards)**: epics and stories of the HOUSE project

## License

The code is released under the [MIT License](LICENSE). The datasets used in the study (NIST, Pecan Street) are not
part of the repository and keep their own terms.
