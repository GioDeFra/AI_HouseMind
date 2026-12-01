# The trainer on a PC of the home

The home server that runs HouseMind is modest: it forecasts, retrains every week with known settings and watches
the drift. The heavy part, the study of the notebooks repeated on the data of the home (time folds, comparison
with the baseline rule, choice of the training window, Optuna, calibrated band, report), runs on a **PC of the
home** paired once with HouseMind (D-54, D-59). The PC needs nothing installed but Docker.

What it does, once started:

- it asks the home server **every night** (01:30 by default) whether a study is due, and once at start;
- it works at the **lowest priority**, on at most 2 cores and 4 GB of memory, for at most 5 hours a night;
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
  digits, valid ten minutes and once, with the command to run on the PC already filled in. In development the
  code is also printed by `docker compose -f deploy/compose.yaml exec forecaster python -m housemind.forecaster.pairing`.
- A copy of this repository on the PC (`git clone`, or the ZIP from GitHub).

## 2. The quick way: one command

With the setup saved and the option **trainer** on, the control page of HouseMind guides the pairing: **Pair a PC**
gives the code and the whole `docker run` command, already filled in with the address of Home Assistant, the code
and the image of the trainer published with each release (`ghcr.io/giodefra/housemind-trainer:<version>`, for x86
and ARM PCs). Paste it in a terminal of the PC with Docker (Docker Desktop on Windows and macOS); nothing else is
needed, not even this repository. `docker logs -f housemind-trainer` shows what it does.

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
| `HOUSEMIND_TRAINER_CPUS` | `2` | Cores the trainer may use |
| `HOUSEMIND_TRAINER_MEMORY` | `4g` | Memory limit |
| `MLFLOW_TRACKING_URI` | | Also log each study to an MLflow server of your own (development) |

To stop it: `docker compose -f deploy/trainer.compose.yaml down`. To remove the token, the reports and any data
of a study in progress as well: `docker compose -f deploy/trainer.compose.yaml down --volumes`. Pairing again
needs a new code.

## 8. Without Docker

For development, on a machine with the conda environment of the repository:

```bash
pip install -e ".[trainer]"
python -m housemind.trainer --server http://192.168.1.20:8765 --code 123456   # once, now
python -m housemind.trainer --server http://192.168.1.20:8765 --daemon       # every night
```
