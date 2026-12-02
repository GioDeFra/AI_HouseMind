# HouseMind

**An application that integrates with Home Assistant to make the home more energy efficient.**

HouseMind reads the home's sensors and controls its devices through Home Assistant. It decides **when it is worth using energy** based on the **electricity price** and **solar production**. Each family adapts it to its own habits and comfort. A **dashboard** shows what is happening and what is expected. An **assistant**, which uses an LLM via API, answers questions and sends alerts only when needed.

It is installed as a **Home Assistant add-on**.

> **Early stage.** On the development house (NIST) the data are prepared and the method is studied end to end: forecasts of solar production, heat pump and household consumption, 24 hours and 2 hours ahead, and an optimizer that plans the battery, heat pump, water heater, appliances and dehumidifier. The production code has started (v0.11.0): five services read a home through Home Assistant, check and store its data, forecast consumption, solar production and the heat pump 24 hours and 2 hours ahead, plan the battery, heat pump, water heater, appliances and dehumidifier with the study's own optimizer and give advice for each device, starting each plan from the measured charge of a real battery and the measured temperature of the water heater's tank when the home has those sensors, with tests, security checks and monitoring. A dashboard in Home Assistant and on the HouseMind page shows the plan, the forecasts with their band and the saving of the day and of the month; an assistant on the LLM the family chooses explains each decision, and short notifications arrive only when there is something worth doing. Each device can then be switched to automatic, one at a time: HouseMind sends the plan to it through Home Assistant, checks every command against the device's limits and the comfort band, reads back whether it was followed, steps aside when someone changes it by hand and goes back to advice when the device does not answer. The forecasts use the same inputs as the study, and the study itself (cross-validation, tuning, calibrated band) runs on each home from a paired PC of the family; the models of the devices are learned on each home's history, and any other sensor the family adds is tried as an input and kept only if the study finds it lowers the error. A guided setup page writes the configuration of the home, with its devices, rules and past readings, and a control page lets the administrator follow and correct HouseMind: once the home is saved it is the administrator's page, with the training on a PC first (its state and the gain of the last study), and the rules and the contract changed from there. A recorded home replayed in a real Home Assistant is checked end to end every week, and a read-only probe looks at the Home Assistant of a real home; HouseMind has not yet run on a real home, and there is no installable add-on yet. Progress is tracked in the [roadmap](#roadmap) below and on Jira.

## Results on the development house

Replay of March 2015 – January 2016 with out-of-sample forecasts, an example tariff and a simulated 10 kWh battery (`notebooks/optimizer/01_optimizer.ipynb`):

| | Net bill | Self-sufficiency |
|---|---|---|
| Devices on their own controllers, with the battery | 279.3 € | 62.9 % |
| HouseMind optimizer | 130.7 € (−53 %) | 71.0 % |
| HouseMind optimizer, perfect forecasts | 87.1 € | 73.2 % |

On the test months (November – January) the saving is 15 %. The heat pump starts less often, while the time outside the comfort band rises; both are discussed in the notebook.

The study that the trainer repeats on each home gives the same scores as the notebooks on the NIST year, with the notebooks' folds and parameters (`python -m housemind.trainer.nist`; nMAE, study / notebook):

| | 24 h | 2 h |
|---|---|---|
| Consumption | 7.64 / 7.64 % | 6.20 / 6.20 % |
| Solar production | 25.42 / 25.41 % | 21.62 / 21.58 % |
| Heat pump | 33.60 / 31.95 % | 32.71 / 32.08 % |

The P10–P90 coverage is within 3 points everywhere. The heat pump at 24 h is 5 % above the notebook, which also reads the simulated alarm; from v0.9.0 the alarm, or any source of home empty the family chooses, reaches the forecaster too.

The planner and the notebook plan with the same program (`src/housemind/planner/optimizer.py`): replayed with it, the
notebook gives the same results to the last digit on the summer week and the same steps as its saved year on the first
week. A closed loop with every device on a synthetic home, run in CI, never goes beyond a limit and costs less than the
same home with every device on its own controller; on one efficiency core, the size of a small home server, a plan of
the whole home takes about 1 s in the median and 12.5 s at worst on the NIST summer week, 0.1 s in winter.

The whole NIST year in closed loop with the services (`PYTHONPATH=src python tests/nist_year.py`, March 2015 – January
2016) replays the notebook's house with the planner of the service in place of the notebook's own: XGBoost forecasts
retrained every week on the past only, the device models refitted every week, the home empty read from the alarm as
the connector reads it. The bill is 122.7 € against 279.3 € for the same home with every device on its own controller
and the battery in its default mode (−56 %), and 130.7 € for the notebook's optimizer. Comfort is 499.5 °C·h outside
the band with someone home against 365.3 °C·h without HouseMind and 577 °C·h for the notebook's optimizer, 36.4 against
33.1 kWh of hot water missing, and no hour above 60 % humidity. Of 8761 plans none fell back to the safe plan; the
slowest reached the 60 s limit.

## Demo

A web page replays four weeks of the NIST house, one per season, and the whole year as the optimizer runs them: the home minute by minute, the plan of each device, the savings, the alerts HouseMind would send and an assistant that answers questions about the moment shown. The house rules can be changed from the page and the weeks recalculated. The demo runs on its own or next to Home Assistant in Docker. Instructions in [`demo/README.md`](demo/README.md).

```bash
python demo/server.py    # then open http://localhost:8765
```

---

## What it will do

- **Forecasts** of solar production, household consumption and heat pump, 2 hours and 24 hours ahead, with uncertainty
- **Plan for the next 24 hours**: when to charge the battery, heat or cool, run the appliances
- **Advice mode**: it suggests, the person decides
- **Automatic mode**: it controls the selected devices, one at a time and only with the administrator's consent
- **Dashboard** with consumption, production, the day's plan and estimated savings
- **Assistant** that answers in plain language and explains the reason behind every decision
- **Notifications only when needed**: a concrete action or a solar surplus to use

## How it will work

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
```

- **Home Assistant** stays at the center of the home: sensors, devices, users and notifications are managed there.
- **HouseMind** adds forecasts and decisions.
- **Each home learns from its own data.** We ship the method, not pre-trained models. From day one HouseMind uses baseline rules and switches to the model only when it forecasts better.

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

| Milestone | Outcome | Status |
|---|---|---|
| **M0** · Kickoff | Goals, repository, Jira and Confluence ready | Done |
| **M1** · Design | Requirements, architecture, database schema, dataset selection | Done: data, forecasts and optimizer studied on the development house (v0.2.0), web demo (v0.3.0), system design (v0.4.0) |
| **M2** · Foundations | Home Assistant connection, local database and a first complete chain | Done: connector, forecaster (baseline rule, model, nightly comparison, drift), battery planner, closed-loop simulation, security, monitoring (v0.5.0) |
| **M3** · Test home | Simulator of the NIST home inside Home Assistant, and a first read-only connection to a real Home Assistant | Done: test home replayed in Home Assistant, end-to-end check against the replayed data, feature list kept with each model, read-only probe (v0.6.0) |
| **M4** · Setup | Guided setup, preferences and roles | Done: setup page for home, contract and sensors, devices with limits proposed from brand and model, CSV history, rules with three profiles, presence and night sources, control page for administrators (v0.7.0) |
| **M5** · Forecasts | The study of the notebooks run on each home (cross-validation, tuning, calibration) on a paired PC or the user's own cloud; the same features in study and production; 2-hour models; heat pump | Done: one feature module shared by notebooks and services, the study on a paired PC in Docker (time folds, window chosen by the folds, Optuna, calibrated band, MLflow and Evidently reports, past weather from the Open-Meteo archive), 2-hour models every 15 minutes, heat pump forecast, changes in the home declared or found, quality checks in CI (v0.8.0) |
| **M6a** · Optimizer | The study's optimizer in the planner, for every device of the home | Done: device models learned on each home (tank, thermal and humidity models, cycle profiles), one optimizer for notebook and planner, three comfort levels, heat pump forecast or managed, home empty and night in real time, hot water forecast, real battery and tank state from their sensors, extra sensors tried by the study and kept only when they help, advice for every device and "start when convenient" from Home Assistant, closed-loop check of every device, solve time on the control page (v0.9.0) |
| **M6b** · Advice | Dashboard, assistant, proactive notifications | Done: dashboard in Home Assistant (sensors and a ready YAML) and on the HouseMind page, assistant on an OpenAI-compatible LLM chosen in the setup with a monthly spending limit and plain answers without it, notifications decided by fixed rules (solar surplus, actions worth 0.20 € or more, comfort and hot water at risk, forecasts far off) with a pause and quiet hours, the cost of each rule from the plans of the last weeks, the question about an electric car (v0.10.0) |
| **M7** · Automatic | Device control, one device at a time | Done: automatic mode per device after a 24-hour trial, with its model ready and an entity chosen in the setup; the plan's first hour as Home Assistant service calls (battery power or mode, water heater and heat pump setpoints, start of cycles, dehumidifier); every command checked against limits and comfort, read back, paused for 4 hours after a change by hand, back to advice after three not followed; the command log on the control page; closed loop with real commands on a synthetic home (v0.11.0) |
| **M8** · Release | Installable add-on; dress rehearsal on a real home and server | To do |

## Planned architecture

Five microservices, shipped as a single Home Assistant add-on: each service is its own process with its own SQLite
database, and they talk through MQTT events (a Mosquitto broker inside the add-on) and small internal REST APIs.

| Service | Responsibility |
|---|---|
| `connector` | The only contact with Home Assistant: readings, history, commands, notifications; weather and prices |
| `forecaster` | Baseline rules and quantile XGBoost for solar, consumption and heat pump, 24 h and 2 h; nightly comparison, weekly retraining, drift, changes in the home |
| `planner` | 24-hour plan of every device in 15-minute steps, every hour and when something changes; advice, device modes, commands in automatic mode, notifications |
| `assistant` | Chat with the LLM the user chooses (any OpenAI-compatible API); the only service holding the API key, kept as an add-on secret and hidden in the logs; a model on a machine of the home (Ollama) needs no key; read-only |
| `web` | Dashboard, setup, rules and chat through Ingress |

The heavy study of each home runs outside the add-on, on a PC of the family paired with a six-digit code (the
`trainer`, in Docker, at night and at low priority, or on the user's own cloud machine through Tailscale): see
[`docs/trainer.md`](docs/trainer.md). Its model only enters as a challenger, and the data are deleted from the PC
once the study is sent.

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

## Development environment

Requires [Anaconda](https://www.anaconda.com/) or Miniconda.

```bash
conda env create -f environment.yml
conda activate Housemind
cp .env.example .env    # then fill in the values
```

- Conda packages are in `environment.yml`; pip-only packages are in `requirements.txt` (installed by `environment.yml`).
- Datasets are **never committed**: they live in the folder set by `DATA_DIR` in `.env`, relative to the repository root or absolute (default `./data`, ignored by Git).
- Notebooks run from any folder of the repository: they find its root through `environment.yml` and read `DATA_DIR` from `.env`.
- To update the environment after a change: `conda env update -f environment.yml --prune`.

### Experiment tracking (MLflow)

The model notebooks log every run to a local MLflow database inside `DATA_DIR`, never in Git: runs in `NIST/runs/mlflow.db`, artifacts (models, tables, figures) in `NIST/runs/mlartifacts/`. No server is needed. To browse the runs, from the repository root:

```bash
mlflow ui --backend-store-uri sqlite:///data/NIST/runs/mlflow.db
```

Then open http://127.0.0.1:5000. Each run also keeps its files in its own folder under `NIST/runs/`, so the results stay readable without MLflow.

### Services

The services are a Python package in `src/housemind`. Install it in the environment, editable, and run the tests:

```bash
pip install -e ".[dev]"
pytest
```

To start the five services with the MQTT broker, from the repository root:

```bash
docker compose -f deploy/compose.yaml up -d --build
```

The connector reads Home Assistant with `HA_URL` and `HA_TOKEN` from `.env` (in the add-on the Supervisor provides both): the first time it imports the hourly history (`HISTORY_DAYS`, default 365), then the 5-minute statistics every 5 minutes, and once an hour a weather forecast from Open-Meteo.

The services pass data to each other inside MQTT events: the connector sends the hourly series and the weather, the forecaster sends the forecast in use (baseline rule or model, chosen by a nightly comparison), the planner plans every device whose model is ready and writes advice. To run the closed loop (forecast, plan, act, again every hour) on an hourly CSV in kW:

```bash
python -m housemind.simulation --house houses/nist.yaml --nist ./data --test-days 28
```

It prints, for baseline forecasts, model forecasts and perfect forecasts, the cost with and without HouseMind and the limits broken. Any other home works with `--csv` (columns `time`, `consumption_kw`, optionally `--pv <column>`).

Each home is described in `houses/<home>.yaml`: copy `houses/example.yaml` and point `HOUSE_CONFIG` (or `HOUSE` with Compose) to it; each service keeps its own SQLite database in `/data`.

### Monitoring

Every service exposes its metrics for Prometheus on `/metrics` (port 9100, internal network only): readings received and refused, data freshness, error and calibration of the forecasts, drift, the model in use, cost and saving of the plans, solve time, failures. With the `monitoring` profile, Prometheus collects them and Grafana shows the *HouseMind* dashboard; the alert rules are in `deploy/monitoring/alerts.yml`:

```bash
docker compose -f deploy/compose.yaml --profile monitoring up -d --build
```

Prometheus answers on http://127.0.0.1:9090 and Grafana on http://127.0.0.1:3000 (user `admin`, password generated at the first start: `docker compose -f deploy/compose.yaml exec grafana cat /run/housemind/secrets/grafana`).

In the add-on the metrics stay inside the container; with a paired PC the same Prometheus, alerts and dashboard
run on the PC, which reads them through the trainer API with the token of the pairing
([docs/trainer.md](docs/trainer.md), section 8).

For the family, the connector writes four sensors in Home Assistant (`sensor.housemind_status`, `_data_age`, `_forecast`, `_saving`) and sends a notification to the phone (`NOTIFY_SERVICE`, for example `notify.mobile_app_<phone>`) when a service stops answering, the readings stop arriving or no new weather forecast arrives for 3 hours, and again when the problem is over. The control page and the CSV import say how much of the history has weather forecasts: Open-Meteo keeps none before 2021, and those hours are learned from the calendar only.

### Test home

A recorded home replayed in a development Home Assistant, next to the services: HouseMind reads it through the connector exactly as it would read a real home. Write the NIST home as a plain hourly CSV once (any other home works from a CSV with `time` in UTC and `consumption_kw`, `pv_kw`), then start everything:

```bash
python -m housemind.testhome csv --nist ./data data/test-home.csv
HOUSE=test-home docker compose -f deploy/compose.yaml -f deploy/test-home.yaml up -d --build
```

On the first start the replay prepares Home Assistant (an owner `housemind` and a token, nothing to type), imports the past of the home as long-term statistics and then writes the readings hour by hour, moved forward by whole weeks so that hours and weekdays stay the same. Home Assistant answers on http://127.0.0.1:8123; the password is in the `testhome` volume:

```bash
docker compose -f deploy/compose.yaml -f deploy/test-home.yaml exec replay cat /run/housemind/testhome/homeassistant-password
```

Alerts go to the notifications of Home Assistant. `down -v` removes the volumes and starts the test home again from scratch.

Since the replayed data are known, the whole path can be checked against them: the series the connector builds, the forecaster's copy, the model inputs computed on it (feature by feature), recent forecasts and plans, HouseMind's sensors in Home Assistant. The check waits until everything holds, at most 25 minutes; the *Test home* workflow runs it every week on a synthetic home:

```bash
docker compose -f deploy/compose.yaml -f deploy/test-home.yaml run --rm check
```

### Looking at a real Home Assistant

Before HouseMind is set up in a home, a read-only probe tells what that Home Assistant has: the power, energy, temperature and humidity sensors, their units and `state_class`, how many days of statistics they keep (hourly and at 5 minutes), the Energy panel, and what keeps a sensor from being used, with the fix. It also proposes a home file built from the Energy panel. Only reading commands can be sent, and the two files stay in `reports/`, which Git ignores:

```bash
python -m housemind.connector.probe --env .env --out reports
```

### Setting up a home

The web service shows a guided setup, opened from Home Assistant through Ingress and only for its administrators. In development it answers on http://127.0.0.1:8099 (`WEB_DEV_ADMIN=1` in compose: the browser of the PC counts as an administrator).

1. **Home and contract.** Place, time zone, currency and unit system come from Home Assistant and can be changed (the pages, the advice, the notifications and the sensors written in Home Assistant use the currency and °C or °F; temperature sensors in °F are accepted; thermostats of an imperial home get whole °F); the tariff starts from an example with time bands F1/F2/F3, to replace with the bill (single price also possible), with the selling price and the contracted power.
2. **Sensors.** The sensors of Home Assistant, by room and kind, each with its last 24 hours, are dragged into boxes (grid, solar, total consumption, heat pump, water heater, appliances, dehumidifier, electric car, other loads, indoor climate). The boxes start filled from the Energy panel and the names, as the probe does; a box accepts only sensors of a fitting kind and unit.
3. **Devices.** Brand and model of each device: the assistant asks the LLM for its technical limits (only brand and model leave the home) and the user confirms them; without network or key they are typed by hand. The electric car is a device like the others.
4. **Map.** The floors and rooms of the home are drawn on a plan, each floor with an outline that holds its rooms, and each device is dragged where it is (its name stays inside its room); its room and floor in the home file follow from the map. Things HouseMind does not plan (fridge, oven, TV) can be added to find one's way. The first map is laid out from the devices; the dashboard shows the same map with the devices that run this hour.
5. **Rules.** Only the rules of the devices present, with base values and three profiles (Saving, Balanced, Comfort); every change makes the planner plan again at once; after the setup they are changed from the control page. Rules can be added to a device as well: more quiet hours or a time to finish by for an appliance, a comfort band for some hours of the day for the heat pump, a higher battery reserve for some hours; the profiles leave them as they are, and each can be removed. Home empty and night come from the sources found in Home Assistant (alarm, people, buttons, phone), chosen and ordered by the user, with the sleep schedule as the last one, used only when no other source answers; before them all comes the night button of HouseMind, pressed by anyone on the dashboard or the control page and off at the next wake-up, and any switch or button of Home Assistant can be added as a night source; personal sources stay off until consent. A preview shows what HouseMind would have decided last night.
6. **Summary.** The checks (missing consumption, no device, double counting, the share the submeters cover) and the list of sensors HouseMind will read; the home file is written only if it passes the same checks as the services, and the services start again with it. If the file cannot be written (in compose `houses/` is read only) the page offers it to download.
7. **CSV history**, optional: a file of past readings (a distributor's 15-minute curve, an inverter export), with the columns matched to the sensors and the time zone; it can be removed as a whole later. The interval of the readings is found from the times and shown with the period: every 15 minutes or finer serves both models (finer readings are added up to 15 minutes), hourly readings serve only the 24-hour model and are never split into quarters, coarser files are refused; with irregular steps the user chooses the interval.

The services talk to the pages through a small internal API (`API_PORT`, internal network only), protected by a key generated at the first start like the MQTT passwords.

### Control page

`admin.html`, for administrators only: the mode of each device (advice, manual, paused, a 24-hour trial before automatic, which shows what would have been commanded) with the button that brings every device back to advice, the commands log, the state of the services, the quality of the data of each sensor (coverage, gaps, values refused by the data contract), the forecast in use with its daily error and drift, the trainings waiting for a decision, the LLM spending. The user's data can be annotated (fault, home empty, exceptional day, with the effect on the training days shown first), exported as CSV and deleted.

### Training on a PC of the home

The heavy part of training can run on a PC of the home instead of the home server (D-54). Pair it once with the six-digit code HouseMind shows, then let it search:

```bash
docker compose -f deploy/compose.yaml exec forecaster python -m housemind.forecaster.pairing
pip install -e ".[trainer]"
python -m housemind.trainer --server http://<home server>:8765 --code <code> --minutes 60
```

The PC downloads the data over the home network, searches the hyperparameters with Optuna and sends back only the best ones; the home server tries them against its own and keeps the better. The forecaster's API is on when `TRAINER_PORT` is set. The full study of the notebooks on each home, a background mode and a guide for Linux, Windows and macOS come in M5.

### Reproducing the results

1. **Environment.** `conda env create -f environment.yml`, then `pip install -e ".[dev]"`. Package versions are pinned in `environment.yml` and `requirements.txt`; models and synthetic data use fixed seeds.
2. **Data.** Download the NIST NZERTF Year 2 data (see `notebooks/dataset_selection.ipynb` and `documents/NIST/`) into `DATA_DIR`. Datasets are never committed.
3. **Study.** Run the notebooks in the order their first cell gives, starting from `csv_to_parquet` and `eda/01_metadata_selection`. Every model run is logged to MLflow (see above) with its metrics and files.
4. **Product.** `pytest` runs every test on synthetic data, as the CI does (the browser tests need `pip install playwright` and `playwright install chromium`, otherwise they are skipped); `DATA_DIR=./data pytest tests/test_real_data.py` adds the closed loop on the NIST home; the simulation command above prints the full table.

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
| `docs/sysml/` | System model in SysML v2: goals and requirements, blocks, hourly cycle, device states |
| `docs/data-contract/` | Data contract for the sensor readings, in Open Data Contract Standard (ODCS) v3.2.0 |
| `src/housemind/` | The services: `common` (configuration, database, events) and `connector`, `forecaster`, `planner`, `assistant`, `web`; `testhome` replays a recorded home in Home Assistant |
| `tests/` | Tests of the services, run with pytest |
| `houses/` | Configuration of each home: sensors, devices, tariff |
| `addon/`, `repository.yaml` | The Home Assistant add-on and its repository; the image is `deploy/addon/Dockerfile`, Mosquitto and the five services started by `housemind.addon` |
| `deploy/` | Docker Compose for the services; `deploy/mosquitto/` broker settings, users and topic permissions; `deploy/monitoring/` Prometheus, alert rules and the Grafana dashboard; `deploy/test-home.yaml` and `deploy/homeassistant/` the test home |
| `.github/` | CI: repository checks, ruff, pytest, the pages in a browser (Playwright), the Docker images and the add-on images for amd64 and aarch64 |

Each notebook lists in its first cell the notebooks to run before it.

## How we work

- Every task starts from a Jira issue in the **HOUSE** project.
- Branches: `feature/HOUSE-NN-short-description` (or `fix/…`), opened from `dev`.
- The `HOUSE-NN` key goes in the commit message and in the PR title, so Jira links the code to the issue.
- Changes reach `dev` only through a PR with green CI. `dev` is merged into `main` at each release, tagged `vX.Y.Z`.
- Keys and tokens live only in `.env` (excluded from Git). **Never in the code.**
- Licensed datasets stay **outside the repository**; notebooks must not save data tables in their outputs.

## Requirements for use (planned)

- Home Assistant OS or Supervised (add-on support required)
- A modest home server: amd64 or aarch64, at least 4 GB of RAM
- Consumption sensors, plus solar production and battery if present, already visible in Home Assistant
- Optional: an API key for the assistant, or none with a model on a machine of the home (Ollama)

## Documentation

- **[Confluence](https://giovdefran.atlassian.net/wiki/spaces/SCRUM/pages/98415)**: vision, requirements, architecture, datasets, costs, decisions, sprint log
- **[Jira](https://giovdefran.atlassian.net/jira/software/projects/HOUSE/boards)**: epics and stories of the HOUSE project

## License

To be defined.
