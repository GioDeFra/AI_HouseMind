# HouseMind

**An application that integrates with Home Assistant to make the home more energy efficient.**

HouseMind reads the home's sensors and controls its devices through Home Assistant. It decides **when it is worth using energy** based on the **electricity price** and **solar production**. Each family adapts it to its own habits and comfort. A **dashboard** shows what is happening and what is expected. An **assistant**, which uses an LLM via API, answers questions and sends alerts only when needed.

It is installed as a **Home Assistant add-on**.

> **Early stage.** On the development house (NIST) the data are prepared and the method is studied end to end: forecasts of solar production, heat pump and household consumption, 24 hours and 2 hours ahead, and an optimizer that plans the battery, heat pump, water heater, appliances and dehumidifier. A web demo replays the results next to Home Assistant. The product is designed: requirements, an architecture of five microservices, the data contract, the configuration of a home and a SysML model of the system. The production code comes next. There is no installable version yet. Progress is tracked in the [roadmap](#roadmap) below and on Jira.

## Results on the development house

Replay of March 2015 – January 2016 with out-of-sample forecasts, an example tariff and a simulated 10 kWh battery (`notebooks/optimizer/01_optimizer.ipynb`):

| | Net bill | Self-sufficiency |
|---|---|---|
| Devices on their own controllers, with the battery | 279.3 € | 62.9 % |
| HouseMind optimizer | 130.7 € (−53 %) | 71.0 % |
| HouseMind optimizer, perfect forecasts | 87.1 € | 73.2 % |

On the test months (November – January) the saving is 15 %. The heat pump starts less often, while the time outside the comfort band rises; both are discussed in the notebook.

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
| **M2** · Foundations | Home Assistant connection and local database | To do |
| **M3** · Test home | Simulator of a real home inside Home Assistant | To do |
| **M4** · Setup | Guided setup, preferences and roles | To do |
| **M5** · Forecasts | Baseline rules, training, nightly comparison, retraining | To do |
| **M6** · Advice | Optimizer, dashboard, assistant and notifications | To do |
| **M7** · Automatic | Device control, one device at a time | To do |
| **M8** · Release | Installable add-on, tested on a real server | To do |

## Planned architecture

Five microservices, shipped as a single Home Assistant add-on: each service is its own process with its own SQLite
database, and they talk through MQTT events (a Mosquitto broker inside the add-on) and small internal REST APIs.

| Service | Responsibility |
|---|---|
| `connector` | The only contact with Home Assistant: readings, history, commands, notifications; weather and prices |
| `forecaster` | Baseline rules and quantile XGBoost for solar, consumption and heat pump; nightly comparison, retraining |
| `planner` | 24-hour plan every hour and on events; advice, device modes, commands in automatic mode, notifications |
| `assistant` | Chat with the LLM via API; the only service holding the API key; read-only |
| `web` | Dashboard, setup, rules and chat through Ingress |

In development each service runs in its own container with Docker Compose, next to Home Assistant and the simulator.
Details are on Confluence, page *03 · Architettura*.

## Privacy

- Readings and history **stay on the home network**.
- Only the **location** (for weather) and the **minimum context** the assistant needs leave the home.
- **No account** to create: Home Assistant users are used.
- Without internet, forecasts, plan and commands keep working. Only the assistant stops.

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
| `.github/` | CI: repository checks and ruff |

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
- Optional: an API key for the assistant

## Documentation

- **[Confluence](https://giovdefran.atlassian.net/wiki/spaces/SCRUM/pages/98415)**: vision, requirements, architecture, datasets, costs, decisions, sprint log
- **[Jira](https://giovdefran.atlassian.net/jira/software/projects/HOUSE/boards)**: epics and stories of the HOUSE project

## License

To be defined.
