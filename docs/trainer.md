# The trainer on a PC of the home

The home server that runs HouseMind is modest: it forecasts, retrains every week with known settings and watches
the drift. The heavy part, the study of the notebooks repeated on the data of the home (time folds, comparison
with the baseline rule, choice of the training window, Optuna, calibrated band, report), runs on a **PC of the
home** paired once with HouseMind (D-54, D-59). The PC needs nothing installed but Docker.

What it does, once started:

- it asks the home server **every night** (01:30 by default) whether a study is due, and once at start;
- it works at the **lowest priority**, within 4 GB of memory and for at most 5 hours a night, on the number of
  cores chosen on the page of the PC (half of them by default);
- a study stopped because the PC was switched off **starts again the next night** from the same data and the
  Optuna trials already done;
- the data of a study stay on the PC **only while the study runs**: once the model is sent, the data and the
  trials are deleted; only the report (aggregate scores, no readings) stays in the trainer's volume;
- the model it sends is only a **challenger**: the home server uses it after it has beaten the current model
  on the days that follow;
- with the model it sends the study's **drift report** (Evidently: how each input of the last four weeks compares
  with the past, aggregate distributions only); the control page links it beside each forecast's last study and
  opens it apart from the pages, its scripts in a sandbox.

Without a PC, the home stays on the baseline rule or on the current model, retrained every week, and the control
page says that no PC is studying.

## 1. Before you start

- The address of the home server, as the PC sees it, with port 8765: for example `http://192.168.1.20:8765`
  (the IP of the Home Assistant machine on the home network), or the Tailscale name of section 6.
- With the Home Assistant add-on: the option **trainer** on (Settings → Add-ons → HouseMind → Configuration),
  a number for port 8765 under **Network** (8765 itself is fine), then a restart of the add-on.
- A **pairing code**: on the control page of HouseMind, under "Study on a PC of the home", **Pair a PC** shows six
  digits, valid ten minutes and once, with the file for the PC already filled in. In development the
  code is also printed by `docker compose -f deploy/compose.yaml exec forecaster python -m housemind.forecaster.pairing`.
- Only for sections 3 to 8: a copy of this repository on the PC (`git clone`, or the ZIP from GitHub).

## 2. The quick way: a double click

With the setup saved and the option **trainer** on, the control page of HouseMind guides the pairing in three steps
(HOUSE-151): **Pair a PC** gives the code, **Download the file for the PC** gives `HouseMind-PC.zip`. Inside, the
file `housemind-pc.yaml`, already filled in with the address of Home Assistant, the code and the image of the
trainer published with each release (`ghcr.io/giodefra/housemind-trainer:<version>`, for x86 and ARM PCs), and a
starter for each system:

| System  | Start                           | Stop                           |
|---------|---------------------------------|--------------------------------|
| Windows | `Start HouseMind (Windows).bat` | `Stop HouseMind (Windows).bat` |
| macOS   | `Start HouseMind (Mac).command` | `Stop HouseMind (Mac).command` |
| Linux   | `start-housemind.sh`            | `stop-housemind.sh`            |

With Docker installed and open (Docker Desktop on Windows and macOS), a double click on the starter checks that
Docker runs, starts the trainer and opens **the page of the PC** on http://localhost:8770. The code works once and
for 10 minutes: the zip is meant to be started soon after it is taken. Ticking **Also keep the history of the home**
adds Prometheus and Grafana (section 8). In a terminal, the same from the unzipped folder:

```bash
docker compose -f housemind-pc.yaml up -d
```

Nothing else is needed, not even this repository.

### The page of the PC

http://localhost:8770, on the PC only, in the look of HouseMind: what the trainer is doing, whether the home server
answers, the studies asked and made with their result against the base rule and the coverage of their band, the
weekly retraining of the server, the drift reports (Evidently), the links to Grafana and Prometheus, the resources
the trainer takes and the last lines of its log. **Study now** starts at once instead of at night, and **This PC** chooses how many cores the studies use (the
starter of the zip gives Docker every core of the PC; the choice applies from the next study).

### The last year with HouseMind

With the first studies, and then every month, the PC plays the last year of the home again (`trainer/replay.py`):
hour by hour the forecasts come from a model trained only on the days before, again every week, with the weather as
it was forecast; the cycles and the car are moved within their rules when they are loaded, the battery is planned by the
service's optimizer and run on the rule of the home server (it stores the real surplus, covers the real deficit and
takes from the plan only the charges from the grid at cheap hours), and only then the hour is settled with what
really happened. The result, the bill with and
without HouseMind month by month and the bound with perfect forecasts, shows on the page of the PC and on the
control page. It is a conservative estimate: presence, the night button, the annotations and the weekly retraining
are left out, heat pump and water heater are not counted. On one year of the Pecan Street home 4373 (no battery,
without weather) it played 340 days in about 15 minutes: 4.5 % saved, 5.4 % at most with perfect forecasts.

The PC plays the year again every month, so the new months join it. Until a model studied on the home enters
service the whole year is played with the default settings; from that day on, the weeks after it are played with
the settings of that study (its hyperparameters, trees and window), which saw only the data before that day. The
monthly chart of the page shows a dotted line where the model of the home took over.

If the home has no battery, the control page can ask to try one (**Try a battery in the replay**): the PC plays the
year again with it, at the next **Study now** or at night, and compares the home without a battery, the same
battery on its own and the battery planned by HouseMind. On the same home, with 10 kWh and 5 kW, the bill falls
by 15.6 % against the home without a battery, and by 3.8 % against the same battery on its own.

The sections below build the same trainer from the repository instead, for development or to change its settings.

## 3. Linux

1. Install Docker Engine and the compose plugin (on Debian or Ubuntu: `sudo apt install docker.io
   docker-compose-v2`, then `sudo usermod -aG docker $USER` and log in again).
2. From the repository folder:

   ```bash
   HOUSEMIND_SERVER=http://192.168.1.20:8765 HOUSEMIND_CODE=123456 \
     docker compose -f deploy/trainer.compose.yaml up -d --build
   ```

3. Check that it paired and asked: `docker compose -f deploy/trainer.compose.yaml logs -f trainer` shows
   `paired with ...` and then the studies sent, or the time of the next check.

Docker starts with the PC, and the trainer with Docker (`restart: unless-stopped`).

## 4. Windows

1. Install **Docker Desktop** (it uses WSL 2; accept when it asks to enable it) and, in its settings, keep
   "Start Docker Desktop when you sign in".
2. In PowerShell, from the repository folder:

   ```powershell
   $env:HOUSEMIND_SERVER = "http://192.168.1.20:8765"
   $env:HOUSEMIND_CODE = "123456"
   docker compose -f deploy/trainer.compose.yaml up -d --build
   ```

3. In Docker Desktop, the container `trainer` shows its logs. The PC must be on at night: in the energy
   settings, let it sleep no earlier than the end of the night's work, or move the check with
   `$env:HOUSEMIND_TRAINER_AT = "20:00"` before `up`.

## 5. macOS

1. Install **Docker Desktop** for Mac (Apple chip or Intel), or `colima` with the `docker` command line
   (`brew install colima docker docker-compose && colima start --cpu 4 --memory 6`).
2. In Terminal, from the repository folder, the same command as on Linux.
3. In Docker Desktop's settings, "Start Docker Desktop when you sign in". A Mac that sleeps at night studies
   when it is awake: set `HOUSEMIND_TRAINER_AT` to a time it is on.

## 6. A machine of your own in the cloud, through Tailscale

The study can also run on a machine of your own outside the home (D-54), never on a shared HouseMind cloud:
the data go only to machines of the user. Tailscale joins that machine to the home network privately:

1. Install Tailscale on the Home Assistant machine (the "Tailscale" add-on of Home Assistant) and on the cloud
   machine, and log in to both with the same account.
2. On the cloud machine, use the Tailscale name or IP of the home server:
   `HOUSEMIND_SERVER=http://homeassistant.<your-tailnet>.ts.net:8765`, then section 2 or 3.
3. Port 8765 stays closed to the internet: only machines of your Tailscale network reach it.

## 7. Settings

| Variable | Default | Meaning |
|---|---|---|
| `HOUSEMIND_SERVER` | (required) | Address of the home server's trainer API |
| `HOUSEMIND_CODE` | | Pairing code, only the first time |
| `HOUSEMIND_TRAINER_AT` | `01:30` | Time of the nightly check, in the PC's time zone (`TZ`) |
| `HOUSEMIND_TRAINER_HOURS` | `5` | Most hours of work in one night |
| `HOUSEMIND_TRAINER_CPUS` | `2` | Cores Docker gives the trainer; the page of the PC chooses how many of them a study uses |
| `HOUSEMIND_TRAINER_MEMORY` | `4g` | Memory limit |
| `MLFLOW_TRACKING_URI` | | Also log each study to an MLflow server of your own (development) |

To stop it: `docker compose -f deploy/trainer.compose.yaml down`. To remove the token, the reports and any data
of a study in progress as well: `docker compose -f deploy/trainer.compose.yaml down --volumes`. Pairing again
needs a new code.

## 8. History of the home server: Prometheus and Grafana on the PC

The decisions stay on the home server, which is always on: the fallback rule, the retraining after drift, the
notifications. The PC can keep the history of it, to look at later: the drift of each input week after week, the
trainings, the plans, the failed commands. The simplest way is the file of the control page with **Also keep the
history of the home** ticked (section 2). With the repository on the PC instead:

```bash
HOUSEMIND_SERVER=http://192.168.1.20:8765 docker compose -f deploy/trainer.compose.yaml --profile monitoring up -d --build
```

Grafana opens on http://127.0.0.1:3000 with the *HouseMind* dashboard, read only and reached from this PC
only; Prometheus is on http://127.0.0.1:9090, with the alerts of `deploy/monitoring/alerts.yml` (for example
`DataDrift`). The add-on needs its option `trainer` on and the PC paired, as for the studies: no other port opens.

How it travels: each service of the add-on exposes its metrics on 127.0.0.1 only, inside the container; the
trainer API passes them on (`/metrics/<service>`) only with the token of the pairing; the trainer on the PC relays
them to Prometheus on the internal network of compose, so Prometheus never holds the token. The data stay in the
home: only counts, durations, errors and scores, no reading of the home.

Prometheus reads only while the PC is on: when it is off the graphs have gaps. The counters (trainings, plans,
commands) are totals, so when the PC is back they still say how many happened meanwhile; only the shape of the
values in between is lost. For the reason of a drift, the Evidently report of the last study is on the control
page.

## 9. Without Docker

For development, on a machine with the conda environment of the repository:

```bash
pip install -e ".[trainer]"
python -m housemind.trainer --server http://192.168.1.20:8765 --code 123456   # once, now
python -m housemind.trainer --server http://192.168.1.20:8765 --daemon       # every night
```
